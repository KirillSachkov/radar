# Testing strategy

For a behavior change, reproduce the failure first at the public boundary and repeat it after the fix.

- Current boundary: the repository command `python3 scripts/check.py`, tested on a valid tree and a disposable invalid export per [verify](verify.md). Check PR eligibility with the installed pipeline gate on the actual PR.
- Instructions: follow the entry from a fresh session with no writes, including the owner's stop conditions.
- Product tests in `tests/` exercise archive import, replay, access and offline CLI output. Test the real Horizon parser with fixed HTTP responses. See [the acceptance plan](../verification.md). Establish the relevant runnable test with each implemented feature. No credentials, real subscribers or network in the offline suite.

Run the [configured checks](project-settings.md) before delivery. Record the revision and the cases actually exercised.
