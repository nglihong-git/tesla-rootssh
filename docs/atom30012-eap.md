# Atom 300.12 EAP experimental adaptation (guard-only and legacy VAPI strategy, real-car verified)

> **Status: guard-only passed on a real car; the first full EAP attempt (writing Base)
> failed and rolled back; switching to the legacy VAPI strategy (Base stays Basic +
> post-startup rewrite) then succeeded on a real car: VAPI_autopilot=Enhanced,
> GUI=true, holding stably; the user has visually confirmed the EAP option appears
> in the car UI. EAP is currently enabled. Branch based on v1.1.14.**
> This is not an upstream-verified feature, and not a "guaranteed trouble-free"
> solution. Before testing on a real car, read "Unverified items / risks" at the
> end of this document.

## Background

The project's original EAP "no module (sdv toggle method)" had only two
restart-protection paths:

- `200.11` default / `fsd-cn`: requires section B `summon`'s "config change does
  not auto-restart" patch to be mounted;
- AMD `300.12`: only patches `CarConfigChangeProcessRestarter::restartProcess()`
  for the exact AMD hash of `libQtCarUtils.so.1.0.0`.

Atom `300.12` is a third build: it matches neither the AMD hash, nor is there a
byte/symbol table usable by the `summon` group. In the old EAP, writing
`VAPI_autopilot=Enhanced` triggers QtCar's config-change restart; the car itself
has `VAPI_autopilotBase=Basic`, and after the config is wiped back, keepalive
writes again, forming a loop (issues #16, #45).

## Exact target of this adaptation

The `libQtCarUtils.so.1.0.0` pulled read-only from your car:

```text
file size           5391480
sha256              fe6a68a54d32f34df0f45f0af29397608e2807186944641c5ad16bcc3e9b92c4
symbol              _ZN31CarConfigChangeProcessRestarter14restartProcessEv
symbol VMA          0x4766e0
file offset         0x4756e0  (4675296), converted from PT_LOAD 0x2aa3e8 -> off 0x2a93e8
first byte          0x41
patch               change the first byte to 0xc3 (ret)
patched sha256      9fbb9a41f7d4e5648f777269869ee59ac8d2a5ef143677d34e22e192673e1319
separate copy       /home/tesla/car-menu/libUtils.eap.atom.patch
xpin state file     /home/thirdparty/eap-patch/.atom30012.xpin
```

The patch is written only when the current lib's SHA-256 is **exactly equal** to
`fe6a68a5…`; every other build falls back to the original `summon` precheck logic
(or fail-closed).

## Code changes

- `mac/eap_mod.py` (`win/scripts/eap_mod.py` kept in sync)
  - Adds the `ATOM30012_*` constants and the `DIRECT_GUARDS` descriptor table,
    generalizing AMD's original prepare / abort / restore logic; AMD's hashes,
    offsets and feature set stay as they were.
  - `apply()` recognition order: AMD exact hash -> Atom exact hash -> other
    builds require `summon` mounted. Atom follows the same flow as AMD: "pause
    QtCar -> mount guard -> write VAPI -> start and verify PID stability".
  - Atom uses the legacy strategy: it does **not** write `VAPI_autopilotBase`
    (stays Basic); the AMD path still writes it.
  - The keepalive retry limit is configurable: Atom allows one post-startup
    VAPI rewrite (`vapi_max=2`), and apply waits 36 seconds after the service
    is stable before the final read-back.
  - `revert()` cleans up both the AMD and Atom guards.
  - Adds `--libcheck PATH`: offline local check of the stock hash, the offset
    byte and the patched hash; does not connect to the car.
- `mac/atom30012_eap_rollback.sh`: standalone Mac-side rollback entry (rolls
  back by default, `--status` is read-only).
- `tests/test_atom30012_eap.py`: 19 offline tests.
- `mac/build.sh`: packages the rollback script into the app's scripts directory.
- On Atom 300.12 without `/sys/kernel/security/xpin`, the guard skips the xpin
  steps (measured: no such module); failure cleanup deletes the guard copy and
  unmounts any mounted target.

### Also fixing the two bugs exposed by issue #64

Issue #64, newly filed upstream on 2027-01-01 (AMD 300.12), points out two
defects in the project's original EAP; Atom reusing the old logic would hit them
too, so this branch fixes both:

1. **Mount verification false negative**: the source column of `/proc/mounts`
   is the underlying block device (e.g. `/dev/mapper/...`), not the bind source
   path `/home/tesla/car-menu/...`; the old code compared `awk '$2==t{print $1}'`
   against the copy path, which necessarily gave `MOUNT_VERIFY_FAILED`; the
   failure-cleanup branch used the same check and could skip the unmount and
   leave the mount in place.
   - Now it only verifies "target is a mountpoint" + "target SHA-256 ==
     patched hash";
   - On abort, unmount whenever the target is a mountpoint (column 2 of
     `/proc/mounts`, the target path, is correct).
2. **Final read-back false success**: the last step of the old `apply()` only
   checked that the `ldvs` output was non-empty, returning `ok: true` even if
   `VAPI_autopilot` had fallen back to Basic / GUI was false.
   - Now, after the service starts, it retries the read-back and strictly
     verifies: `VAPI_autopilot=Enhanced`; guard builds also require
     `GUI_actuallySmartSummonAvailable=true` and `GUI_useAutopark2=true`; the
     AMD path still requires `VAPI_autopilotBase=Enhanced`;
   - Any mismatch runs `revert()` and returns failure.

### Safety protection after a reboot

Previously the EAP keepalive was started at boot by `fixip.sh`, but after a
reboot the bind-mount/xpin guard is lost. If keepalive kept writing
`VAPI_autopilot` at that point, it would trigger the config restart again.

The Atom keepalive now checks the target library's actual SHA-256 at the very
start of `once()`:

```sh
GH=$(sha256sum /usr/tesla/UI/lib/libQtCarUtils.so.1.0.0 2>/dev/null | awk '{print $1}')
if [ "$GH" != "<ATOM30012_PATCHED_SHA>" ]; then
  # record .guard.missing only once, skip VAPI/features writes
  return 0
fi
```

Therefore:

- **Guard present**: keeps Enhanced / the EAP toggles normally;
- **Guard lost after a reboot**: keepalive is still started by fixip.sh, but
  does not write VAPI, avoiding the loop;
- Writing resumes only after remounting the guard with the App's "E. One-click
  restore after car reboot" or another `--apply`.

## Verification completed offline

```text
$ .venv/bin/python mac/eap_mod.py --libcheck atom_libQtCarUtils.so.1.0.0
{
  "ok": true,
  "guard": "atom30012",
  "state": "original",
  "sha256": "fe6a68a5...",
  "offset": 4675296,
  "byte_at_offset": "41",
  "patched_sha256": "9fbb9a41...",
  "expected_patched_sha256": "9fbb9a41..."
}
```

Note: the stock hash, the symbol file offset, the first byte and the patched
hash all agree. Passing `libcheck` **only means the bytes are right**, not that
real-car behavior is verified.

Unit tests cover:

- Exact hash / separate copy / xpin command construction;
- Atom apply no longer requires `summon`, and includes the service start/stop
  and PID stability steps;
- If guard preparation fails, it aborts before any DataValue write;
- Unknown builds must still pass the `summon` precheck;
- keepalive's guard self-check runs before `record_orig` / VAPI writes;
- `revert` handles both AMD/Atom guards and clears the eap mark in `trs_state`;
- `status` distinguishes `guard=none` from `guard=atom30012`;
- mountpoint + target hash verification (no longer comparing the `/proc/mounts`
  source column);
- When the final read-back is Basic it must roll back, no false success.
- guard-only only mounts the guard and restarts QtCar to load it, writes no
  VAPI/EAP, and creates no keepalive; a service failure automatically reverts
  the guard.
- `original.properties` only records the keys EAP writes (including the guard's
  Base); a single-key failure in the restore loop continues and reports the
  failed key.
- Without an xpin module, the xpin save/disable steps are skipped; on failure
  the guard copy is cleaned up.

## Real-car guard-only results (2027-01-01)

Run on a 2021 Model 3 / Atom A3950 / 2026.26.300.12, mounting the guard only,
writing no EAP:

- The first `--guard-only` failed on that car, which has no
  `/sys/kernel/security/xpin/enforce`: nothing mounted, no service restarted,
  no VAPI written; it was then changed to save/disable xpin only when the
  module exists, and failure cleanup deleting the separate copy was completed.
- Retry succeeded:
  - `guard=atom30012`; target library SHA-256 = `9fbb9a41…`;
  - QtCar / QtCarVehicle restarted and stable (PID 21378 / 22364, rechecked
    running 43s / 33s);
  - `VAPI_autopilot=Basic`, `VAPI_autopilotBase=Basic`; no keepalive
    installed, no EAP config written.
- `--guard-only-revert` succeeded:
  - Unmounted the guard, deleted the copy, restored the stock hash
    `fe6a68a5…`;
  - Restarted QtCar / QtCarVehicle (PID 24025 / 24947), stable afterwards;
  - `guard=none`; the EAP keepalive / hook still do not exist;
  - `/home/thirdparty/eap-patch/` is an empty directory, `/home/tesla/car-menu/`
    has no guard copy.

**That guard-only round did not run a full `--apply`.**

## First full EAP test (writing Base=Enhanced, failed and auto-rolled back)

After guard-only passed, a full `--apply` was run (at that time Atom also wrote
Base):

- Successful stages: guard mounted; the EAP toggles, `VAPI_autopilot=Enhanced`
  and `VAPI_autopilotBase=Enhanced` were written successfully on the spot;
  after QtCar / QtCarVehicle restarted the services were stable.
- Final read-back failed and auto-rolled back:
  - `VAPI_autopilot = Basic` (fell back)
  - `VAPI_autopilotBase = Enhanced`
  - `GUI_actuallySmartSummonAvailable = false`
  - `GUI_useAutopark2 = false`
- keepalive log:
  - `set VAPI_autopilot 2 (was Basic); attempt 1, retry in 30s`
  - `VAPI_autopilot still wiped back to Basic after the first write: stopping, no more automatic rewrites, to avoid a QtCar restart loop`
- Conclusion: **the guard loads and the services are stable, but under the
  write-Base=Enhanced strategy VAPI gets wiped back to Basic.**

Fixed and verified along the way during the rollback:

- Original-value recording changed from all 310 lines of `FEATURE_*` to only
  the 10 keys EAP writes (including the guard's `VAPI_autopilotBase`),
  skipping `@invalid`;
- The `sdv` restore loop continues on a single-key failure, outputting
  `FAIL:<key>` and `RESTORE_TOTAL/FAILED`;
- `FEATURE_enableTeslaLanePositionAlgo=true`, left over from the first
  failure, was restored to the baseline false; the EAP-related keys match the
  baseline item by item; the test directory was cleaned up.

## Second full EAP test (legacy VAPI strategy, succeeded)

Based on PR #27's real-car verification (which explicitly states
`VAPI_autopilotBase` stays Basic and the EAP UI is visible) and the issue #64
leads, changed to:

- Do not write `VAPI_autopilotBase`; let it stay Basic;
- keepalive may write `VAPI_autopilot` once more after QtCar starts (total
  write cap of 2, 30s backoff);
- `apply` waits 36 seconds after the service is stable to let the rewrite
  window take effect, then strictly reads back;
- Keeps the Atom guard, the guard hash self-check, the final read-back and
  automatic rollback.

Measured results on 2027-01-01:

- `apply` returned `ok=true`, no rollback triggered.
- Final read-back: `VAPI_autopilot=Enhanced`, `VAPI_autopilotBase=Basic`,
  `GUI_actuallySmartSummonAvailable=true`, `GUI_useAutopark2=true`.
- eap.log:
  - Recorded 10 lines of EAP-related original values;
  - 07:13:42 first VAPI write (retry in 30s);
  - 07:14:13 second VAPI write (retry in 60s);
  - 07:15:15 `VAPI_autopilot held Enhanced, clearing retry count`.
- Rechecked 60 seconds later: `eap_vapi_retry=0`, `eap_vapi_gaveup=false`,
  VAPI still Enhanced, Base still Basic, both GUI flags still true; no
  fallback after more than 2 minutes.
- Services stable: QtCar PID 24013 running 139s, QtCarVehicle PID 25099
  running 130s.
- Current state: **EAP is enabled**, `guard=atom30012`, keepalive running,
  the fixip hook written, `original.properties` has the 10 target keys. All 7
  EAP toggles are at their target values.

This shows that **at the technical-state level** the legacy strategy works on
this Atom 300.12 car. On 2027-01-01 the user visually confirmed the EAP option
appears in the car UI (upstream issue #64's AMD legacy strategy once had values
holding but no UI change, so this real-car confirmation step is necessary).
The actual driving features (such as Autopark / lane change) still need
verification under safe conditions; do not assume every feature is fully
usable just because the UI appears.

## Current reproduction / follow-up verification

- EAP is currently enabled; after a reboot the guard is lost, and when
  keepalive detects the guard missing it skips writes; you need to run
  `eap_mod.py --apply` again or the App's "E. One-click restore after car
  reboot".
- If the UI turns out to have no actual EAP functionality, roll back with
  `cd mac && ./atom30012_eap_rollback.sh`.
- The rollback stops keepalive, restores from the 10-line
  `original.properties`, removes the hook, sets disabled, unmounts the guard,
  restores xpin, restarts QtCar/QtCarVehicle and clears the eap mark in
  `trs_state`.

## Rollback script

```sh
cd mac
./atom30012_eap_rollback.sh              # roll back
./atom30012_eap_rollback.sh --status     # read-only view
```

It is just a standalone entry to `eap_mod.py --revert`, independent of the
GUI; it needs SSH tunnel 2200 available. The rollback performs:

- Stop keepalive;
- Write back `original.properties` with `sdv`;
- Remove the EAP hook from `fixip.sh`;
- Write the `disabled` sentinel, clear `.vapi.*`;
- Unmount the Atom guard's bind-mount, restore xpin, delete
  `libUtils.eap.atom.patch`;
- Restart QtCar/QtCarVehicle, clear the eap mark in `trs_state`.

In an emergency, even if the GUI is broken, as long as the tunnel is
available, run this script first.

## Unverified items / risks

- **The legacy strategy succeeded on a real car**: VAPI Enhanced + GUI true
  stable, and the user visually confirmed the EAP option appears; the actual
  driving features still need verification under safe conditions, and
  DataValue/UI success must not be equated with every feature being fully
  usable.
- The latest upstream feedback (#55 / #61 / #64 / #65) shows: Atom 300.12 is
  still not on upstream's supported list; AMD 300.12 has also had cases of
  "values hold Enhanced but there is actually no EAP option".
- Atom uses the legacy strategy: it does not write
  `VAPI_autopilotBase=Enhanced` (stays Basic); the idea comes from PR #27's
  AMD real-car verification; on Atom, only DataValue and GUI flag stability
  are confirmed so far.
- The `ret` patch on `restartProcess()` is confirmed to load and keep the
  services stable, but its blocking effect, "config changes really do not
  restart QtCar", has not yet been verified separately with a trigger test.
- Atom 300.12 has no `/sys/kernel/security/xpin`; the no-xpin path was tested
  on a real car, but guard/xpin state consistency after a reboot has not been
  verified step by step.
- EAP is currently enabled; after a reboot the guard is lost, and a reboot
  test has not yet been run. To return to the baseline, use the rollback
  script.
- keepalive runs SHA-256 on the 5.4 MB library every 5 seconds, a slight CPU
  overhead; if bus load becomes noticeable, it could check `/proc/mounts`
  first and only then hash;
- The App's EAP status UI has no dedicated "guard" indicator yet (the
  `--status` JSON has a `guard` field);
- Do not treat this adaptation as a general solution for 200.11 / AMD 300.12
  / other firmware; they still follow their original paths.
