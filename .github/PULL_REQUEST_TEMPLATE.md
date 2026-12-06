## Summary

Describe the changes in this pull request.

## Verification Scope

Check all that were actually executed:
- [ ] `python3 scripts/check_public_export.py`
- [ ] `pytest tests/ -q`
- [ ] `python scripts/android_test_harness.py --self-check`
- [ ] `./android/gradlew -p android :app:testDebugUnitTest --rerun :app:assembleDebug`
- [ ] Android emulator UI/functional verification
- [ ] Physical device verification

## Safety & Invariants Checklist

- [ ] Preserves V1 strictly read-only contract (no remote control paths)
- [ ] Keeps exact 6 source Android Manifest permissions (no `CAMERA`)
- [ ] All modified/added `.kt` / `.py` files are `<= 500` lines and zero `rememberInfiniteTransition`
- [ ] No personal paths, private domains, tokens, keystores, or unredacted screenshots
