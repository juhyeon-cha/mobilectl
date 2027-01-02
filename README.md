# mobilectl

한 Mac에서 여러 코딩 에이전트가 Expo 앱을 검증할 때 네이티브 빌드와 기기 사용을 한 번에 한 작업으로 제한합니다. macOS의 파일 잠금으로 동일 사용자 계정의 실행을 조정합니다. 별도 서버나 Python 패키지는 필요 없습니다.

## 사용 예

```sh
mobilectl status
mobilectl cleanup --dry-run
mobilectl sync example --source "$PWD"
mobilectl preview example --source "$PWD"
mobilectl plan example ios --source "$PWD"
mobilectl test example ios --source "$PWD" --wait 120
mobilectl test example android --source "$PWD"
mobilectl build example ios
mobilectl open example android --source "$PWD"
mobilectl close example
```

- `--source`에는 검증할 Git 작업 폴더를 지정합니다. 생략하면 설정 파일의 source를 씁니다. 커밋되지 않은 변경이나 다른 저장소가 감지되면 중단합니다.
- `sync`는 전용 검증 폴더를 대상 커밋으로 옮깁니다. 수정 중인 작업 폴더에서 실행하려면 먼저 변경을 커밋하세요. Git이 무시하는 파일과 환경 변수는 복사하지 않습니다.
- `preview`는 프로젝트의 Storybook을 실행합니다. 종료하려면 Ctrl+C를 누르세요.
- `plan`은 실행 상태와 빌드 재사용 여부를 보여줍니다. `test`는 Expo가 계산한 네이티브 입력의 지문과 산출물을 확인하고 필요할 때 빌드합니다. `build`는 빌드를 명시적으로 요청합니다.
- `test`는 전용 Metro 서버와 지정한 기기를 시작하고 디버그 앱을 설치합니다. Expo Agent CLI의 `smoke --no-start`로 앱이 실행되는지 검사하고 화면을 저장합니다. 기능별 동작이나 실제 센서 검증은 별도입니다.
- `open`은 `test`와 같은 조건에서 시작하지만 smoke 검사를 하지 않고 기기, 앱, Metro를 켜 둡니다. 화면을 직접 눌러 볼 때 씁니다. 켜 둔 동안 잠금을 유지하므로 다른 기기 작업은 시작되지 않습니다. `close`, Ctrl+C, 시간 제한(`--minutes`, 기본 60분) 가운데 하나로 끝나며, `open`이 시작한 기기와 Metro만 정리합니다.
- `close`는 해당 프로젝트의 `open`을 끝내고 정리될 때까지 기다립니다. 직접 켠 기기나 다른 프로젝트의 세션은 끄지 않습니다.
- `--wait`는 다른 mobilectl 잠금을 기다리는 초 단위 시간입니다. 기본값은 0입니다. 외부 빌드, 켜진 기기, 8081 포트가 감지되면 기존 세션을 보존하고 종료합니다.
- `cleanup --dry-run`은 캐시 크기만 표시합니다. 자동 삭제는 지원하지 않습니다.

## 설치

Apple Silicon Mac에서 Python 3.10 이상, Git, Node.js, npm, Xcode와 CocoaPods, Android SDK, JDK를 준비하세요. Expo 프로젝트에 npm 잠금 파일과 Expo fingerprint CLI가 필요합니다. 설치된 Expo Agent CLI의 실행 파일도 준비하세요.

```sh
python3 -B -m unittest -v
mkdir -p ~/.local/bin ~/.config/mobilectl
install -m 755 mobilectl.py ~/.local/bin/mobilectl
cp -n config.example.json ~/.config/mobilectl/config.json
```

`~/.local/bin`을 PATH에 포함하세요. 프로젝트마다 검증 전용 Git 작업 폴더를 만듭니다. 아래 명령은 프로젝트 루트에서 실행합니다.

```sh
git worktree add --detach "$HOME/mobile-verify/example" HEAD
cd "$HOME/mobile-verify/example"
npm ci
shasum -a 256 package-lock.json
```

앱이 하위 폴더에 있다면 npm 명령은 그 폴더에서 실행하세요. 설정의 source와 verify는 Git 루트의 절대 경로이고 subdir은 루트에서 앱까지의 상대 경로입니다. deps에는 설치한 package-lock.json의 SHA-256 값을 넣습니다. 잠금 파일 변경 후 검증 폴더에서 의존성을 다시 설치하고 값을 갱신하세요.

config.example.json의 나머지 값을 로컬 환경에 맞추세요. ios는 시뮬레이터 ID, scheme은 Xcode 워크스페이스와 앱 이름, bundle은 앱 식별자입니다. 두 플랫폼의 앱 식별자가 같다고 가정합니다. link는 Expo 개발 클라이언트의 실행 URL로 일반 디버그 앱에서는 키를 생략합니다. watch를 검사하려면 페어링된 기기 ID를 watch에, 내장 앱 파일명과 식별자를 watch_app과 watch_bundle에 넣고 `mobilectl test example watch`를 실행하세요. Watch는 실행과 화면 캡처까지만 확인합니다.

경로와 기기 ID는 로컬 설정에만 두세요. 설정의 path는 PATH 앞에 추가됩니다. Android는 기존 ARM64 가상 기기 하나를 사용합니다. 네이티브 폴더는 Expo가 생성하며 코드 저장소에서는 무시해야 합니다. Expo 오프라인 모드를 사용하므로 첫 빌드에 필요한 템플릿을 준비하세요. Gradle과 CocoaPods는 누락된 의존성을 받을 수 있습니다.

## 실행 정책

| 조건 | 처리 |
|---|---|
| 여유 공간 80 GiB 이상 | 목표 충족 |
| 50 GiB 이상 80 GiB 미만 | 사용량 표시 후 허용 |
| 30 GiB 이상 50 GiB 미만 | 정리 후보 검토 후 --reviewed 필요 |
| 30 GiB 미만 | 네이티브 실행 차단 |
| Gradle, Xcode, Metro | 각각 동시 작업 2개 |
| 다른 기기나 빌드 사용 중 | 시작 보류 |

빌드 결과와 최근 캡처는 `~/Library/Caches/mobilectl/<프로젝트>`에 저장합니다. Android APK는 검증 폴더에 남습니다. 작업 중 강제 종료되면 다음 실행 전에 status로 잔여 프로세스를 확인하세요. 앱 데이터 초기화나 다른 세션 종료는 수행하지 않습니다.

## 선택 사항인 에이전트 연결

`python3 install_hooks.py`는 기존 사용자 설정을 백업하고 Codex와 Claude Code의 PreToolUse 목록에 Bash 검사기를 추가합니다. 실행 전 도구와 설정을 검토하고 클라이언트에서 필요한 신뢰 승인을 진행하세요. 적용 후 새 세션에서 확인하세요. 제거할 때는 각 설정에서 mobilectl hook 명령이 있는 항목만 제거하세요.

검사기는 일반적인 직접 빌드와 가상 기기 실행 명령을 감지합니다. 임의 스크립트 내부, GUI, 다른 사용자 계정까지 통제하는 보안 기능은 없습니다. 다른 도구가 동시에 기기를 시작하는 상황을 완전히 막을 수 없습니다. 신뢰할 수 있는 프로젝트만 검증하세요.
