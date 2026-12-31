# Tesla Root SSH Ported to Android —— Feasibility Study

> Research Target: `/Users/zhaoyueyin/tesla-rootssh-win` (.NET 10 WinForms, five tabs, 3 backend Python scripts + embedded CPython)
> Conclusion Date: First-hand verification based on AOSP source code, Android official documentation, and libaums source code

---

## I. Summary in One Sentence

**Porting is feasible, and it is not a "watered-down version" — four out of the five functional modules can be ported 100% equivalently; only one (writing the last sector of the USB drive) requires changing the implementation path and depends on the device model and firmware.**

| Feature | Android Feasibility | Basis |
|---|---|---|
| ① Writing the last sector of the USB drive | Feasible (requires implementation change, doable without root) | USB Host API + `claimInterface(itf, true)` unbinds the kernel usb-storage driver and sends SCSI `WRITE(10)` directly |
| ① HTTP 8000 (Head unit polling) | Fully feasible | Standard Socket, running in a foreground service |
| ① Reverse SSH 2222 (Receiving `ssh -R`) | Fully feasible | Apache MINA SSHD server natively supports `tcpip-forward` |
| ② Head unit config switches (320/6410 items) | Fully feasible | Pure SSH execution of `ldvs` / `sdv`, unrelated to Python |
| ③ Custom commands | Fully feasible | MINA SSHD client or sshj |
| ④ File management | Fully feasible | SSH client + SFTP subsystem |
| ⑤ AI-assisted modification | Fully feasible | Pure HTTP + local TSV matching |
| PC network card MAC address | **Cannot be obtained** (Android 6+ stubbornly returns `02:00:00:00:00:00`, targetSdk≥30 returns `null`) | However, the current Windows version actually only writes the **IP** to the USB drive; MAC is not mandatory |
| PC ARP table (finding IP on the head unit side) | **Cannot be read without root** (Android 10+ completely blocks `/proc/net`) | Switch to "direct transmission of phone IP", or discovery via phone-side polling |

**Decisive good news**: Although the MAC and ARP table items cannot be obtained, `BuildTrigger()` in the current Windows version only passes a single IP into the USB drive sector:

```csharp
// PageHome.cs:177  ——  only IP is used, MAC is not used
return "/bin/sh -c 'for H in " + ips + "; do curl -fsS -m 3 -o /home/tesla/fixip.sh http://$H:8000/fixip.sh && break; done; ...'";
```

`__PC_MAC__` in `fixip.template.sh` is merely an optional acceleration item for revwatch, while `__PC_IPS__` is the primary path. Therefore, the Android version only needs to obtain the **IPv4 address of the phone's WLAN**, which Android fully supports. **The missing MAC does not constitute a blocker; it only makes the head unit side reconnect a few seconds slower (one less ARP hit).**

---

## II. The Only True Technical Difficulty: Writing USB Sectors Without Root

### 2.1 Mechanism (First-hand verification, not speculation)

Android's USB Host API allows regular apps to claim mass storage interfaces **and supports forcibly unbinding kernel drivers**. AOSP's JNI implementation does precisely this:

```cpp
// frameworks/base/core/jni/android_hardware_UsbDeviceConnection.cpp:98-114
if (usb_device_claim_interface(device, interfaceID)) {
    if (force && errno == EBUSY) {
        usb_device_connect_kernel_driver(device, interfaceID, false); // Unbind usb-storage
        usb_device_claim_interface(device, interfaceID);              // Retry
    }
}
```

The corresponding Kotlin/Java side is `deviceConnection.claimInterface(usbInterface, true)` — **the second parameter `true` means "disconnect kernel driver when necessary"**.

SELinux also confirms that this path is open to regular apps (`private/app.te:157`):
```
allow { appdomain -isolated_app_all ... } usb_device:chr_file { read write getattr ioctl };
```

Conversely, **when rooted, writing directly to `/dev/block/sdX` is explicitly prohibited by SELinux for regular apps**:
```
# private/domain.te:702
neverallow { domain -kernel -init -recovery } block_device:blk_file { open read write };
```
Thus, the two paths are mutually exclusive: without root, use the USB Host API (BOT+SCSI); with root, use block devices.

### 2.2 Ready-Made Implementation: libaums

[`magnusja/libaums`](https://github.com/magnusja/libaums) (Apache-2.0) has already completed the entire chain. Its `ScsiBlockDevice` provides the exact trio we need:

```kotlin
// libaums/src/main/java/me/jahnen/libaums/core/driver/scsi/ScsiBlockDevice.kt
override fun init() {           // INQUIRY + TEST_UNIT_READY + READ_CAPACITY(10)
    ...
    blockSize = readCapacityResponse.blockLength      // 512 or 4096
    lastBlockAddress = readCapacityResponse.logicalBlockAddress
}
override val blocks: Long get() = lastBlockAddress.toLong()   // Note: This is the "maximum addressable LBA"
override fun write(deviceOffset: Long, buffer: ByteBuffer) {
    require(buffer.remaining() % blockSize == 0) { "buffer.remaining() must be multiple of blockSize!" }
    writeCommand.init(deviceOffset.toInt(), buffer.remaining(), blockSize)  // deviceOffset is LBA, not bytes
    transferCommand(writeCommand, buffer)
}
```

### 2.3 Three Must-Know Pitfalls

**Pitfall 1: `blocks` is the maximum LBA, not the block count.** The `logicalBlockAddress` returned by `READ CAPACITY(10)` is **the last addressable LBA**, i.e., `total sectors - 1`. Meanwhile, `Sectors` in the Windows version is the total count:

```csharp
// UsbDisk.cs:17-18
public long Sectors => Size / 512;   // Total count
public long Lba => Sectors - 2;      // Second to last
```

Therefore, the mapping for the Android version is:

```
Target LBA = bd.blocks - 1     (not blocks - 2)
```

Writing incorrectly means writing to the very last sector, which the head unit cannot read — and **without throwing an error**, making it the hardest type of bug to debug.

**Pitfall 2: The endpoint parameter order of `UsbCommunicationFactory` and `UsbMassStorageDevice` is reversed.**

```kotlin
// UsbMassStorageDevice constructor: ..., inEndpoint, outEndpoint
// UsbCommunicationFactory.createUsbCommunication: ..., outEndpoint, inEndpoint
```
Passing them in reverse results in a connection that can be opened, but `bulkTransfer` forever returns `-1`.

**Pitfall 3: libaums does not expose `BlockDeviceDriver`.** `blockDevice` in `UsbMassStorageDevice.init()` is a local variable that only outputs `partitions`. To obtain the raw block device, you must **bypass `UsbMassStorageDevice`** and call two factories directly:

```kotlin
val comm = UsbCommunicationFactory.createUsbCommunication(um, dev, itf, outEp, inEp)
val bd   = BlockDeviceDriverFactory.createBlockDevice(comm, lun = 0)
bd.init()
```
The benefit is that partition table parsing is skipped along the way (which we don't need for FAT32 anyway).

### 2.4 4K Logical Sectors: A Current Hidden Issue in the Windows Version

`ScsiBlockDevice.write()` enforces `buffer.remaining() % blockSize == 0`. If the USB drive has 4K logical sectors (common in high-capacity drives in recent years), writing 512 bytes throws an exception immediately.

**The Windows version actually suffers from the same problem**: `UsbDisk.Write()` uses `WriteFile(h, payload, 512, ...)` to write to `\\.\PhysicalDriveN`, which fails with `ERROR_INVALID_PARAMETER` on 4K logical sector drives (requiring 4096 alignment). Current practical testing uses 512-byte drives, so it hasn't surfaced.

The Android version fixes this cleanly along the way (read-modify-write the entire block):

```kotlin
val bs = bd.blockSize
val buf = ByteBuffer.allocate(bs)
if (bs == payload.size) {
    buf.put(payload)
} else {
    bd.read(target, buf.duplicate().also { it.position(0); it.limit(bs) })  // Read whole block
    buf.position(0)
    buf.put(payload)          // Overwrite only the first 512 bytes
}
buf.position(0); buf.limit(bs)
bd.write(target, buf)
```

### 2.5 Side Effects (Must inform users in the UI)

`claimInterface(itf, true)` unbinds `usb-storage`. Upon receiving the uevent, `vold` treats the USB drive as "removed", and mounted file systems are unmounted. After writing and calling `releaseInterface()`, **the system does not necessarily remount automatically; unplugging and replugging is usually required**. This issue does not exist on Windows (Windows allows simultaneous mounting and raw sector writing).

---

## III. Reverse SSH 2222: Protocol Layer Fully Equivalent

The MINA SSHD server fully supports RFC 4254 §7. Original text from official documentation `docs/port-forwarding.md`:

> Port forwarding as specified in RFC 4254 - section 7 is fully supported by the client and server. ... The key player in this capability is the configured `ForwardingFilter` ... **By default, this capability is disabled** - i.e., the user must provide an implementation and call the appropriate `setForwardingFilter` method.

**Refused by default; must be explicitly enabled**. This is the easiest pitfall to step into: without setting a filter, the head unit's `ssh -R` will fail silently (revwatch on the head unit side keeps retrying, flooding logs, looking like a network issue).

```kotlin
val sshd = SshServer.setUpDefaultServer()
sshd.port = 2222
sshd.host = "0.0.0.0"
sshd.keyPairProvider = SimpleGeneratorHostKeyProvider(keyFile.toPath())
sshd.publickeyAuthenticator = PublickeyAuthenticator { user, key, _ ->
    user == "rev" && key.type == authorized.type && key.data.contentEquals(authorized.data)
}
// Allow only 127.0.0.1:2200/2201, equivalent to server_requested() in rev_ssh_server.py
sshd.forwardingFilter = object : ForwardingFilter {
    override fun canListen(address: SshdSocketAddress?, session: Session?) =
        address != null && (address.hostName == "127.0.0.1" || address.hostName == "localhost")
            && address.port in setOf(2200, 2201)
    override fun canConnect(...) = false
}
sshd.start()
```

This aligns the port semantics with the Windows version **1:1**: Head unit `ssh -R 127.0.0.1:2200:127.0.0.1:2222 rev@PHONE` → Phone local `127.0.0.1:2200` connects through to the head unit sshd's 2222. The judgment logic of `ServiceMgr.PortUp(2200)` is ported as-is.

Known pitfalls on the Android side (official `docs/android.md` explicitly states "does not target Android as a supported platform"):
- **BouncyCastle conflict**: Android comes with its own BC; you must call `Security.removeProvider("BC")` before adding your own.
- Missing `user.home` / `user.dir` → Must configure `PathUtils.setUserHomeFolderResolver()` + `OsUtils.setCurrentWorkingDirectoryResolver()`.
- Performance: SFTP reaches only 1~1.7 MB/s under the default BC provider; using `AndroidOpenSSLSecurityProviderRegistrar` from `sshd-contrib` or `-Dorg.apache.sshd.security.provider.BC.Cipher=none` can reach 7 MB/s (issue #686). Sufficient for the file management page, but care must be taken when dumping the 6410 configuration items.

Rely only on `sshd-core` (do not pull in `sshd-sftp` / `sshd-scp` / `sshd-ldap`), and add `sshd-sftp` separately for the file management page.

---

## IV. Background Keep-Alive: Real Limitations of Android 12/13/14/15

This area is much stricter than Windows and is **the only place where the user experience might degrade** after porting.

| Version | Limitation | Countermeasure |
|---|---|---|
| 12+ | Background cannot start foreground services | Start only when Activity is visible; auto-start on boot via `BOOT_COMPLETED` + special exemptions |
| 14+ | FGS must declare type + corresponding permission, otherwise `MissingForegroundServiceTypeException` | Use `connectedDevice` type |
| 15+ | `dataSync` type capped at cumulative 6 hours per 24h, timeout triggers `Service.onTimeout()` | **This is precisely why `dataSync` should not be used** |
| All versions | Doze suspends network access (processes aren't killed, ports aren't closed, but new connections are unreachable) | `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS` + `WifiLock` |

**Choose the type `connectedDevice` instead of `dataSync`** for the following reason: one of the runtime prerequisites for `connectedDevice` is that " `UsbManager.requestPermission()` has been called", and our workflow naturally calls it (to write the USB drive). This satisfies the prerequisite while avoiding the 6-hour quota of Android 15.

Key Manifest items:
```xml
<uses-permission android:name="android.permission.FOREGROUND_SERVICE"/>
<uses-permission android:name="android.permission.FOREGROUND_SERVICE_CONNECTED_DEVICE"/>
<uses-permission android:name="android.permission.WAKE_LOCK"/>
<uses-permission android:name="android.permission.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS"/>
<uses-permission android:name="android.permission.POST_NOTIFICATIONS"/>  <!-- 13+ -->
<uses-feature android:name="android.hardware.usb.host" android:required="true"/>
```

---

## V. Architecture Mapping: WinForms Five Tabs → Android Five Tabs

| Windows File | Android Equivalent | Description |
|---|---|---|
| `Program.cs` | `App.kt` + `Application` | Crash logs → `Thread.setDefaultUncaughtExceptionHandler` |
| `MainForm.cs` (TabControl) | `MainActivity` + `ViewPager2` / `BottomNavigationView` | Five tabs 1:1 |
| `PageHome.cs` | `HomeFragment` | Disk dropdown → `UsbSector.findMassStorage()`; Network card → `WifiManager` |
| `UsbDisk.cs` | `UsbSector.kt` | P/Invoke `CreateFileW` → USB Host API + libaums |
| `ServiceMgr.cs` | `TunnelService` (Foreground Service) | `Process.Start(python)` → In-process coroutines + MINA SSHD |
| `Backend.cs` | `SshRepo.kt` | `ssh.exe` subprocess → MINA SSHD client (**Must change, Android has no OpenSSH executable**) |
| `scripts/agent_server.py` | `Http8000.kt` | 3 endpoints, handwriting 60 lines of `ServerSocket` is sufficient, no framework needed |
| `scripts/rev_ssh_server.py` | MINA SSHD inside `TunnelService` | asyncssh → MINA |
| `scripts/car_config.py` | `ConfigRepo.kt` | `ldvs`/`sdv` logic translated directly; retain four entry points `--dump`/`--write`/`--restore`/`--export` |
| `scripts/catalog.tsv` | `assets/catalog.tsv` | **UTF-8 encoding pitfall does not recur**: Android defaults to UTF-8 and reads directly via `assets.open()` |
| `PageConfig.cs` | `ConfigFragment` | 320 lines of `DataGridView` → `RecyclerView` + `ListAdapter` |
| `PageCmd.cs` | `CmdFragment` | Command history, up/down arrows, stop, clear screen ported directly |
| `PageFiles.cs` | `FilesFragment` | `ls -la` parsing + SFTP upload/download + `.bak` logic |
| `PageAI.cs` | `AiFragment` | Bigram matching algorithm in pure Java can be copied directly |
| `app.manifest` / `UAC` | No equivalent | Android has no concept of privilege elevation; delete the `ServiceMgr.IsAdmin()` section entirely |

**More things can be deleted than imagined**:
- Embedded CPython (`scripts/runtime/python.exe`, the 188MB bulk in publish) → Deleted entirely. The logic of the three scripts combined is less than 600 lines; rewriting in Kotlin is cleaner.
- UAC privilege elevation prompt bar, `app.manifest`, `RelaunchElevated()` → No corresponding concept.
- `netstat | findstr` port probing → `ServerSocket` self-check, faster.

---

## VI. Phased Rollout Path

### Phase A: Pure Software, Zero Risk, Verifiable Same-Day (2~3 Person-Days)

Implement only HTTP 8000 + Reverse SSH 2222 + Tabs ②③④⑤, **skipping the USB drive**.

- Applicable Scenario: The head unit has already triggered `fixip.sh` via a USB drive once, and persistence is already in place (`/home/tesla/revwatch.sh` + `/etc/sv/tcmd`). Subsequent reconnections do not require a USB drive.
- This phase covers daily usage 100% and carries entirely zero disk-writing risk.
- Verification: Install APK on phone → Tap "Start SSH Tunnel Only" → Head unit side `ssh -R` connects → Phone `127.0.0.1:2200` connects successfully → All five tabs green.

### Phase B: Writing USB Sectors (3~5 Person-Days + Real Device Adaptation)

- libaums integration + Target LBA mapping (note `blocks - 1`) + 4K sector read-modify-write.
- Known unstable point: [issue #237](https://github.com/magnusja/libaums/issues/237) where `bulkTransfer` returns `-1 errno 0` on certain device models (63 discussion entries, still open). Alternative: libaums built-in `libusbcommunication` module (NDK + libusb, bypassing the Android USB API).
- **Multi-device verification is mandatory**: At least one Qualcomm, one MediaTek, and one older device model (Android 10).
- Definition of Success: Phone writes → Plugged into head unit → `ss -lnt` shows 2222 → 2200 tunnel connects.

### Phase C: Optional Root Path (1 Person-Day)

When the phone is already rooted, directly call `open("/dev/block/sdX")` + `lseek((blocks-1)*bs)` + `write`, bypassing the BOT layer with a magnitude higher stability. Used as a fallback if Phase B fails.

**Total approximately 6~9 person-days**, excluding multi-device physical debugging.

---

## VII. Three Things That Need Early Decisions

1. **Precise `sdv` syntax remains unconfirmed** (the Windows version is also stuck here). The Android version inherits the same uncertainty; risk is neither increased nor decreased — but physical device verification is required to ensure that the "Off/On" buttons actually take effect.
2. **The 6410 project currently only has 320 items**. `catalog.tsv` needs expansion; this is platform-independent, but the Android version amplifies this gap (narrow phone screen, paging experience for 320 items is worse than Windows; virtual scrolling must be added).
3. **The phone's IP changes**. The Windows version relies on `netstat` + user network card re-selection; on Android, IPs change more frequently upon WiFi switching. It is recommended to add "Remember last successful IP" + automatic retry on Tab ①, otherwise head unit revwatch will have to wait 3~5 seconds for an ARP hit.

---
## VIII. References

- USB Host Official Documentation (Explicitly supports filtering Mass Storage Class + `claimInterface(intf, forceClaim)`): https://developer.android.com/develop/connectivity/usb/host
- AOSP `claimInterface` force implementation (Unbinding kernel driver on EBUSY): https://android.googlesource.com/platform/frameworks/base/+/refs/heads/main/core/jni/android_hardware_UsbDeviceConnection.cpp
- Linux usbfs `USBDEVFS_CLAIMINTERFACE` semantics: https://docs.kernel.org/driver-api/usb/usb.html
- SELinux forbidding normal apps from writing to block devices: https://android.googlesource.com/platform/system/sepolicy/+/refs/heads/main/private/domain.te
- SELinux granting USB device nodes to normal apps: https://android.googlesource.com/platform/system/sepolicy/+/refs/heads/main/private/app.te
- libaums (including ScsiBlockDevice / BlockDeviceDriver source code): https://github.com/magnusja/libaums
- libaums bulkTransfer stability issues: https://github.com/magnusja/libaums/issues/237
- MINA SSHD Port Forwarding Official Documentation: https://github.com/apache/mina-sshd/blob/master/docs/port-forwarding.md
- MINA SSHD Android Support Statement and Known Pitfalls: https://github.com/apache/mina-sshd/blob/master/docs/android.md
- MINA SSHD Android Performance Issues: https://github.com/apache/mina-sshd/issues/686
- FGS Types and Permissions (Android 14): https://developer.android.com/about/versions/14/changes/fgs-types-required
- FGS `dataSync` 6-Hour Quota (Android 15): https://developer.android.com/about/versions/15/behavior-changes-15
- Doze / App Standby Impact on Network: https://developer.android.com/training/monitoring-device-state/doze-standby
- MAC Address Hardcoded to `02:00:00:00:00:00` (Android 6): https://developer.android.com/about/versions/marshmallow/android-6.0-changes
- `/proc/net` Access Restriction (Android 10): https://developer.android.com/about/versions/10/privacy/changes