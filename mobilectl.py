#!/usr/bin/env python3
"""A cooperative, single-user mobile test queue for macOS."""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess as sp
import sys
import time

HOME = Path.home()
CONFIG = HOME / ".config/mobilectl/config.json"
CACHE = HOME / "Library/Caches/mobilectl"
SIM = ["xcrun", "simctl"]
GIB = 1024**3


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def read(*args, cwd=None):
    return sp.check_output(args, cwd=cwd, text=True, timeout=120).strip()


def run(*args, cwd=None, timeout=1800):
    with background(*args, cwd=cwd) as proc:
        code = proc.wait(timeout)
        if code:
            raise sp.CalledProcessError(code, args)


def policy(free):
    if free < 30:
        return "block"
    if free < 50:
        return "review"
    return "target" if free < 80 else "ok"


@contextlib.contextmanager
def lease(path, wait):
    with path.open("a+") as lock:
        until = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                require(time.monotonic() < until, "다른 mobilectl 작업이 진행 중입니다.")
                time.sleep(0.5)
        yield


def snapshot():
    devices = json.loads(read(*SIM, "list", "devices", "-j"))["devices"]
    active = [d["name"] for group in devices.values() for d in group
              if d["state"] != "Shutdown"]
    processes = read("ps", "-axo", "pid=,args=").splitlines()
    busy = []
    for line in processes:
        if re.match(r"\s*\d+\s+(?:/[^ ]*/)?(?:xcodebuild|qemu-system-\S+|emulator)(?:\s|$)", line) or (
            "GradleWrapperMain " in line or "org.gradle.launcher.GradleMain " in line
        ):
            busy.append(line.split()[0])
    return active, busy


def free_space():
    return shutil.disk_usage(CACHE).free / GIB


def check(active, busy, free, reviewed):
    require(not active and not busy,
            f"기존 기기 또는 작업을 유지합니다. 기기 {active}, PID {busy}")
    require(policy(free) != "block", "여유 공간 30 GiB 미만입니다.")
    require(policy(free) != "review" or reviewed,
            "50 GiB 미만입니다. cleanup --dry-run 확인 후 --reviewed를 사용하세요.")


def git(root, *args):
    return read("git", "-C", root, "-c", "core.fsmonitor=false", "--no-optional-locks", *args)


def verify_source(project, source, sync):
    base = Path(project["verify"])
    original = Path(source or project["source"]).resolve()
    require(git(original, "rev-parse", "--path-format=absolute", "--git-common-dir") ==
            git(base, "rev-parse", "--path-format=absolute", "--git-common-dir"),
            "다른 저장소입니다.")
    for root in (original, base):
        require(not git(root, "status", "--porcelain"), f"미커밋 파일이 있습니다. 먼저 커밋하세요. {root}")
    revision = git(original, "rev-parse", "HEAD")
    if git(base, "rev-parse", "HEAD") != revision:
        require(sync, "검증 폴더의 커밋이 다릅니다. sync 명령을 먼저 실행하세요.")
        require(git(base, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD",
                "검증 폴더가 분리된 HEAD 상태여야 합니다.")
        run("git", "-C", base, "switch", "--detach", revision)
    require(git(base, "rev-parse", "HEAD") == revision, "커밋 불일치")
    print("검증 커밋", revision, flush=True)
    return base / project.get("subdir", "")


def deps_id(root):
    return hashlib.sha256((root / "package-lock.json").read_bytes()).hexdigest()


def fingerprint(root, platform):
    data = read(root / "node_modules/.bin/fingerprint", "fingerprint:generate",
                "--platform", platform, "--concurrent-io-limit", "2", cwd=root)
    return json.loads(data)["hash"]


def artifact(root, out, p, platform):
    if platform == "android":
        return root / "android/app/build/outputs/apk/debug/app-debug.apk"
    return out / "DerivedData/Build/Products/Debug-iphonesimulator" / (p["scheme"] + ".app")


def build(root, out, p, platform):
    run(root / "node_modules/.bin/expo", "prebuild", "--platform", platform,
        "--no-install", "--no-clean", cwd=root)
    require(not git(root, "status", "--porcelain"), "prebuild가 추적 파일을 변경했습니다. 검증 폴더를 확인하세요.")
    if platform == "ios":
        run("pod", "install", "--no-repo-update", cwd=root / "ios")
        run("xcodebuild", "-workspace", p["scheme"] + ".xcworkspace",
            "-scheme", p["scheme"], "-configuration", "Debug", "-destination",
            "platform=iOS Simulator,id=" + p["ios"], "-derivedDataPath", out / "DerivedData",
            "-jobs", "2", "-parallel-testing-enabled", "NO", "build", cwd=root / "ios")
    else:
        run("./gradlew", ":app:assembleDebug", "--max-workers=2", "--no-parallel",
            "--build-cache", "-PreactNativeArchitectures=arm64-v8a", cwd=root / "android")
    require(artifact(root, out, p, platform).exists(), "빌드 산출물이 없습니다.")


def wait_for(probe, seconds, message):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if probe():
            return
        time.sleep(1)
    raise RuntimeError(message)


@contextlib.contextmanager
def background(*args, cwd):
    proc = sp.Popen(args, cwd=cwd, start_new_session=True)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(12)
            except sp.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()


def listening(port):
    with socket.socket() as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


@contextlib.contextmanager
def ios_device(udid):
    run(*SIM, "boot", udid)
    try:
        run(*SIM, "bootstatus", udid, timeout=180)
        yield
    finally:
        run(*SIM, "shutdown", udid, timeout=60)


def android_start(stack, root, avd, apk, p):
    require(not listening(5554) and not listening(5555), "에뮬레이터 포트 사용 중")
    adb = ["adb", "-s", "emulator-5554"]
    require("emulator-" not in read("adb", "devices"), "Android 에뮬레이터 사용 중")
    proc = stack.enter_context(background("emulator", "-avd", avd, "-port", "5554",
                                          "-no-window", "-no-audio", "-no-boot-anim",
                                          "-no-snapshot-save", cwd=root))
    def ready():
        require(proc.poll() is None, "에뮬레이터가 시작되지 않았습니다.")
        return sp.run([*adb, "shell", "getprop", "sys.boot_completed"],
                      capture_output=True, timeout=10).stdout.strip() == b"1"
    wait_for(ready, 180, "Android 부팅 시간 초과")
    require(read(*adb, "emu", "avd", "name").splitlines()[0] == avd, "AVD 불일치")
    run(*adb, "install", "-r", apk)
    run(*adb, "reverse", "tcp:8081", "tcp:8081")
    if p.get("link"):
        run(*adb, "shell", "am", "start", "-a", "android.intent.action.VIEW",
            "-d", p["link"], p["bundle"])
    else:
        run(*adb, "shell", "monkey", "-p", p["bundle"], "1")
    return adb


@contextlib.contextmanager
def session(root, out, cfg, p, target, binary):
    android = target == "android"
    require(not listening(8081), "8081 포트의 기존 서버를 보존합니다.")
    with contextlib.ExitStack() as stack:
        metro = stack.enter_context(background(root / "node_modules/.bin/expo", "start",
                                               "--localhost", "--port", "8081",
                                               "--max-workers", "2", cwd=root))
        def ready():
            require(metro.poll() is None, "Metro 시작 실패")
            return listening(8081)
        wait_for(ready, 90, "Metro 시작 시간 초과")
        if android:
            android_start(stack, root, cfg["avd"], binary, p)
        else:
            phone = p["ios"]
            stack.enter_context(ios_device(phone))
            run(*SIM, "install", phone, binary)
            if p.get("link"):
                run(*SIM, "openurl", phone, p["link"])
            else:
                run(*SIM, "launch", phone, p["bundle"])
            if target == "watch":
                watch = p["watch"]
                stack.enter_context(ios_device(watch))
                run(*SIM, "install", watch, binary / "Watch" / p["watch_app"])
                run(*SIM, "launch", watch, p["watch_bundle"])
                run(*SIM, "io", watch, "screenshot", out / "watch.png")
        yield metro


def smoke(root, out, cfg, p, target, binary):
    platform = "android" if target == "android" else "ios"
    with session(root, out, cfg, p, target, binary) as metro:
        shot = out / (platform + ".png")
        require(metro.poll() is None, "Metro가 종료되었습니다.")
        run("node", cfg["agent_cli"], "smoke", "--" + platform, "--no-start",
            "--port", "8081", "--screenshot", shot, cwd=root, timeout=200)
        require(shot.stat().st_size > 0, "화면 캡처가 비었습니다.")
        print(shot)


def hold(root, out, cfg, p, target, binary, minutes):
    """close가 표시 파일을 지우거나 시간이 다 되면 이 실행이 시작한 것만 정리한다."""
    mark = out / "open"
    mark.write_text(target)
    try:
        with session(root, out, cfg, p, target, binary) as metro:
            print(f"열림 {target}, 최대 {minutes}분. 끝나면 mobilectl close를 실행하세요.", flush=True)
            until = time.monotonic() + minutes * 60
            while mark.exists() and time.monotonic() < until:
                require(metro.poll() is None, "Metro가 종료되었습니다.")
                time.sleep(1)
    finally:
        mark.unlink(missing_ok=True)


def close(out, lock):
    """이 프로젝트의 open만 끝낸다. 잠금이 풀리면 기기와 Metro도 정리된 것이다."""
    mark = out / "open"
    require(mark.exists(), "열어 둔 기기가 없습니다.")
    mark.unlink(missing_ok=True)
    with lease(lock, 90):
        print("닫음")


def native(args, cfg, p, root, out):
    target = args.platform
    require(target != "watch" or p.get("watch"), "Watch 미설정")
    platform = "android" if target == "android" else "ios"
    binary = artifact(root, out, p, platform)
    stamp = out / (platform + ".hash")
    compatible = binary.exists() and stamp.exists() and stamp.read_text() == fingerprint(root, platform)
    active, busy = snapshot()
    free = free_space()
    print(f"{free:.1f} GiB / {policy(free)} / 기기 {active} / 실행 PID {busy}")
    print("빌드 재사용" if compatible else "새 빌드 필요")
    if args.command == "plan":
        if active or busy or free < 30 or (free < 50 and not args.reviewed) or listening(8081):
            print("실행 보류")
        return
    check(active, busy, free, args.reviewed)
    require(not listening(8081), "기존 Metro 세션을 보존합니다.")
    if not compatible or args.command == "build":
        stamp.write_text("")
        build(root, out, p, platform)
        stamp.write_text(fingerprint(root, platform))
    if args.command == "test":
        require(Path(cfg["agent_cli"]).is_file(), "Expo Agent CLI 경로를 확인하세요.")
        check(*snapshot(), free_space(), args.reviewed)
        smoke(root, out, cfg, p, target, binary)
    if args.command == "open":
        check(*snapshot(), free_space(), args.reviewed)
        hold(root, out, cfg, p, target, binary, args.minutes)


# Guard shell entry points, including scripts commonly used by Expo projects.
DIRECT = re.compile(
    r"""(?:^|[;|&(\n`]|(?:-[a-z]*c|sudo|env|exec|command|xcrun|npx|bunx|pnpm exec|npm exec)\s+["']?)"""
    r"""\s*(?:[A-Za-z_]\w*=\S+\s+)*(?:(?:xcrun|npx|bunx|npm exec|pnpm exec)\s+(?:--yes\s+)?)?(?:[./~][^\s]*/)?(?:"""
    r"xcodebuild(?!\s+-(?:version|help|list|showBuildSettings)\b)|"
    r"gradlew?(?!\s+(?:--version|--help|-v)\b)|emulator(?!\s+-(?:list-avds|version|help))|"
    r"simctl\s+(?:boot|create|clone|erase|delete|shutdown|install|launch|openurl)|"
    r"adb\b[^;&|\n]*?\s(?:install|emu|shell\s+am)|"
    r"expo(?:@\S+)?\s+(?:run:(?:ios|android)|prebuild|start\s+--(?:ios|android))|"
    r"@expo/agent-cli(?:@\S+)?\s+(?:dev(?::run)?|smoke)(?![^;&|\n]*?\s--(?:plan|web|help)\b)|"
    r"(?:npm|pnpm|yarn|bun)\s+(?:run(?:-script)?\s+)?(?:ios|android)(?=[:\s]|$)|"
    r"react-native\s+run-(?:android|ios)|open\s+-a\s+Simulator"
    r""")(?=$|[\s;&|)"'\x60:])"""
)


def hook(event):
    data = event.get("tool_input") or {}
    command = data.get("command", data.get("cmd", ""))
    if isinstance(command, list):
        command = " ".join(command)
    if not isinstance(command, str):
        return None
    if DIRECT.search(command.replace("\\\n", "")):
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "Use mobilectl status, then mobilectl plan/test/build PROJECT ios|android|watch."
        }}


def configure(cfg):
    os.environ.update(CI="1", EXPO_NO_TELEMETRY="1", EXPO_OFFLINE="1",
                      COCOAPODS_DISABLE_STATS="true", STORYBOOK_DISABLE_TELEMETRY="1")
    os.environ.update(cfg.get("env", {}))
    os.environ["PATH"] = os.pathsep.join([*cfg.get("path", []), os.environ["PATH"]])


def main():
    if sys.argv[1:] == ["hook"]:
        decision = hook(json.load(sys.stdin))
        if decision:
            print(json.dumps(decision))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    commands.add_parser("cleanup").add_argument("--dry-run", required=True, action="store_true")
    commands.add_parser("close").add_argument("project")
    for name in ("sync", "preview", "plan", "build", "test", "open"):
        sub = commands.add_parser(name)
        sub.add_argument("project")
        sub.add_argument("--source", help="Git worktree to verify (clean HEAD)")
        sub.add_argument("--wait", type=int, default=0, help="Lock timeout in seconds")
        if name in ("plan", "build", "test", "open"):
            sub.add_argument("platform", choices=("ios", "android", "watch"))
            sub.add_argument("--reviewed", action="store_true")
        if name == "open":
            sub.add_argument("--minutes", type=int, default=60, help="Close automatically after this long")
    args = parser.parse_args()
    cfg = json.loads(CONFIG.read_text())
    configure(cfg)
    CACHE.mkdir(parents=True, exist_ok=True)
    lock = CONFIG.parent / "native.lock"
    if args.command == "status":
        free = free_space()
        print(f"여유 {free:.1f} GiB / {policy(free)}")
        try:
            with lease(lock, 0):
                print("잠금 없음")
        except RuntimeError:
            print("잠금 사용 중")
        active, busy = snapshot()
        print("실행 기기", active, "빌드·에뮬레이터 PID", busy)
        print("프로젝트", ", ".join(cfg["projects"]))
        return
    if args.command == "cleanup":
        for item in [*CACHE.iterdir(), HOME / "Library/Developer/Xcode/DerivedData",
                     HOME / "Library/Developer/CoreSimulator/Devices", HOME / ".gradle/caches"]:
            if item.is_dir():
                run("du", "-sh", item)
        return
    p = cfg["projects"][args.project]
    require(re.fullmatch(r"[a-zA-Z0-9_-]+", args.project), "잘못된 프로젝트 이름")
    out = CACHE / args.project
    out.mkdir(exist_ok=True)
    if args.command == "close":
        close(out, lock)
        return
    with contextlib.ExitStack() as locks:
        if args.command in ("test", "build", "open"):
            locks.enter_context(lease(lock, args.wait))
        locks.enter_context(lease(CONFIG.parent / (args.project + ".lock"), args.wait))
        root = verify_source(p, args.source, args.command == "sync")
        require(deps_id(root) == p["deps"], "package-lock 변경. 검증 폴더의 의존성을 갱신하세요.")
        require((root / "node_modules/.bin/expo").exists(), "검증 폴더에 의존성을 설치하세요.")
        if args.command == "sync":
            return
        if args.command == "preview":
            require("storybook" in json.loads((root / "package.json").read_text())["scripts"],
                    "Storybook 미설정")
            run("npm", "run", "storybook", cwd=root, timeout=None)
        else:
            native(args, cfg, p, root, out)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, sp.SubprocessError) as error:
        print("mobilectl:", error, file=sys.stderr)
        sys.exit(1)
