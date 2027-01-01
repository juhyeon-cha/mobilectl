# mobilectl

Read [README.md](README.md) for the operator workflow. Keep the example configuration portable. Keep real project paths, device IDs, credentials, logs and screenshots outside Git.

## Local verification with mobilectl

- Develop against the checkout. Run `python3 -B -m unittest -v` and `python3 -B mobilectl.py --help` from the repository root. The installed command may represent a different revision.
- For changes to concurrency or cleanup, exercise contention between processes and failures before and after resource acquisition. Hold the native lock through verification and teardown. Release only resources owned by this invocation.
- For policy changes, cover both sides of each disk boundary and the review path. Keep cleanup read-only. For hook changes, exercise allowed and blocked commands, repeated installation and preservation of existing entries with temporary fixtures.
- Keep tests independent of live devices and personal settings. For authorized live checks, inspect `mobilectl status` first and respect the project workflow. Report simulated tests separately from observed builds and device tests.
- Update the README and example configuration alongside interface changes. Treat installing a revision, changing user hooks and publishing as separate operations that require the user's request.
