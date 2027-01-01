"""Car library patch data (Tesla INFOZ 2026.26.200.11).

Offsets ported entry by entry from the upstream public repos: 
  vent        ZZctines/tesla-infoz-vent-intro
  theater     ZZctines/tesla-infoz-theater-video
  drivemodes  ZZctines/tesla-infoz-drive-modes-tlssc
  otahide     ZZctines/tesla-infoz-ota-hide
  summon      ZZctines/tesla-infoz-smart-summon-utils
  fsd         ZZctines/tesla-infoz-fsd-control

The six groups share copies such as /home/tesla/car-menu/libGUI.patch, with non-overlapping offsets: every push writes
'absolute target bytes', and enabling/rolling back only changes that group's few sites, without affecting the others.
Each site carries old (stock bytes): verified against the copy before pushing, abort on mismatch (a firmware change means mismatch).

Dual-build (2026.26.200.11 stock / fsd-cn) compatibility:
  - each entry's base off/old/new keeps the stock build's (upstream) offsets and bytes unchanged;
  - per_build['fsd-cn'] gives the fsd-cn build's offset/stock bytes/patch bytes (symbol location preferred);
  - entries with sym are relocated by .dynsym symbol when switching builds (old takes the actual entry bytes);
  - entries confirmed removed on fsd-cn / not 100% confirmable are safely skipped (skip / per_build skip),
    without affecting other entries in the group, and are listed explicitly in the status/apply return.
"""

FILES = {
    "CG": {"path": "/usr/tesla/UI/lib/libQtCarGUI.so.1.0.0",
           "copy": "/home/tesla/car-menu/libGUI.patch", "svc": "qtcar"},
    "CV": {"path": "/usr/tesla/UI/lib/libQtCarVAPI.so.1.0.0",
           "copy": "/home/tesla/car-menu/libVAPI.patch", "svc": "qtcar-vehicle"},
    "CU": {"path": "/usr/tesla/UI/lib/libQtCarUtils.so.1.0.0",
           "copy": "/home/tesla/car-menu/libUtils.patch", "svc": "qtcar-vehicle"},
}

XPIN = "/sys/kernel/security/xpin/enforce"

GROUPS = [
    {
        "id": 'vent',
        "title": 'Passenger vent shutoff / vehicle welcome animation',
        "desc": 'Makes VehicleUtils::supportsVentShutoff() always true, so the passenger vent can be shut off in the China region too; supportsVehicleIntro() is only available on the stock build (fsd-cn no longer has that symbol, safely skipped, does not affect vent shutoff).',
        "patches": [
            {"sub": 'supportsVentShutoff always true (passenger vent shutoff)', "var": 'CG', "off": 63942000, "old": 'e9ab8360fe', "sym": '_ZN12VehicleUtils19supportsVentShutoffEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 57918048, 'old': 'e9bba098fe'}}},
            {"sub": 'VehicleUtils::supportsVentShutoff always true (passenger vent shutoff, VAPI side)', "var": 'CV', "off": 7284608, "old": 'e90b22e8ff', "sym": '_ZN12VehicleUtils19supportsVentShutoffEv', "new": 'b001c39090', "only_builds": ['fsd-cn']},
            {"sub": 'supportsVehicleIntro always true (welcome animation)', "var": 'CG', "off": 63839056, "old": '55534883', "sym": '_ZN12VehicleUtils20supportsVehicleIntroEv', "new": 'b001c390', "skip_builds": ['fsd-cn'], "skip_reason": 'fsd-cn: full .dynstr and strings of all three libraries have no supportsVehicleIntro / VehicleIntro (function removed/inlined, no matching entry), safely skipped'},
        ],
    },
    {
        "id": 'theater',
        "title": 'Theater / video in all gears / theater fullscreen / Boombox',
        "desc": 'Unlocks theater tap access and video playback in all gears, plus the in-gear theater fullscreen button (symbol-located, works on both builds); Boombox 9 sites adapted for both builds (fsd-cn maps to sites inside ExternalSpeakerSettings / ExternalSoundDropdown, jump distances corrected for that build layout).',
        "patches": [
            {"sub": 'Theater tap access + playback in all gears', "var": 'CG', "off": 47288112, "old": '415455534883ec2064488b2c2528', "sym": '_ZN14TheaterManager14theaterAllowedEi', "new": 'b001c39090909090909090909090', "per_build": {'fsd-cn': {'off': 44200640, 'old': '5389f3e858', 'new': 'b001c39090'}}},
            {"sub": 'Theater tap access + playback in all gears', "var": 'CG', "off": 53530928, "old": '4156534883ec', "sym": '_ZN12VideoManager28allowVideoPlaybackInAllGearsEv', "new": 'b801000000c3', "per_build": {'fsd-cn': {'off': 49444928, 'old': '415653488d', 'new': 'b001c39090'}}},
            {"sub": 'Theater in-gear fullscreen (top-left fullscreen/restore button)', "var": 'CG', "off": 63853440, "old": '4156534883ec', "sym": '_ZN12VehicleUtils27fullscreenAppsInGearAllowedEv', "new": 'b001c3909090', "per_build": {'fsd-cn': {'off': 57838912, 'old': '415653488d', 'new': 'b001c39090'}}},
            {"sub": 'Boombox (9 sites: 5 immediates / 2 always-0 / 1 jump / 1 call swap)', "var": 'CG', "off": 48202226, "old": 'e879e655ff', "new": 'b801000000', "per_build": {'fsd-cn': {'off': 45055970, 'old': 'e8898861ff', 'new': 'b801000000'}}},
            {"sub": 'Boombox (9 sites: 5 immediates / 2 always-0 / 1 jump / 1 call swap)', "var": 'CG', "off": 48202363, "old": 'e8f0e555ff', "new": 'b801000000', "per_build": {'fsd-cn': {'off': 45056091, 'old': 'e8108861ff', 'new': 'b801000000'}}},
            {"sub": 'Boombox (9 sites: 5 immediates / 2 always-0 / 1 jump / 1 call swap)', "var": 'CG', "off": 48202385, "old": 'e8dae555ff', "new": 'b801000000', "per_build": {'fsd-cn': {'off': 45056113, 'old': 'e8fa8761ff', 'new': 'b801000000'}}},
            {"sub": 'Boombox (9 sites: 5 immediates / 2 always-0 / 1 jump / 1 call swap)', "var": 'CG', "off": 48202661, "old": 'e8c6e455ff', "new": 'b801000000', "per_build": {'fsd-cn': {'off': 45056381, 'old': 'e8ee8661ff', 'new': 'b801000000'}}},
            {"sub": 'Boombox (9 sites: 5 immediates / 2 always-0 / 1 jump / 1 call swap)', "var": 'CG', "off": 48203656, "old": 'e8e3e055ff', "new": 'b801000000', "per_build": {'fsd-cn': {'off': 45057300, 'old': 'e8578361ff', 'new': 'b801000000'}}},
            {"sub": 'Boombox (9 sites: 5 immediates / 2 always-0 / 1 jump / 1 call swap)', "var": 'CG', "off": 48057770, "old": 'e8a11a58ff', "new": '31c0909090', "per_build": {'fsd-cn': {'off': 44923482, 'old': 'e8f18d63ff', 'new': '31c0909090'}}},
            {"sub": 'Boombox (9 sites: 5 immediates / 2 always-0 / 1 jump / 1 call swap)', "var": 'CG', "off": 48058333, "old": 'e86e1858ff', "new": '31c0909090', "per_build": {'fsd-cn': {'off': 44923962, 'old': 'e8118c63ff', 'new': '31c0909090'}}},
            {"sub": 'Boombox (9 sites: 5 immediates / 2 always-0 / 1 jump / 1 call swap)', "var": 'CG', "off": 48058341, "old": '7504', "new": 'eb59', "per_build": {'fsd-cn': {'off': 44923970, 'old': '7504', 'new': 'eb2c'}}},
            {"sub": 'Boombox (9 sites: 5 immediates / 2 always-0 / 1 jump / 1 call swap)', "var": 'CG', "off": 48203909, "old": 'e8e6f155ff', "new": 'e8c6f155ff', "per_build": {'fsd-cn': {'off': 45057565, 'old': 'e84e9361ff', 'new': 'e82e9361ff'}}},
        ],
    },
    {
        "id": 'drivemodes',
        "title": 'Acceleration modes / traction control / TLSSC / auto shift / AP speed limit / USS ten zones',
        "desc": 'Traction slider / TLSSC (GUI+VAPI) / auto shift (GUI+VAPI + FEATURE_autoshiftDREnabled, rollback restores the original value) / AP speed limit / USS ten zones (symbol/dual-build table adaptation); auto shift, like EAP/A, requires the summon config-restart guard to be mounted; acceleration modes adapted at 4 sites for both builds, TLSSC country approval on fsd-cn is an explicit country comparison (no 1-byte bitmap), so isStopsApprovedCountryCode is made always true to cover CN; the USS ten-zone RUBBERBAND_status revert is already satisfied stock on fsd-cn, safely skipped.',
        "patches": [
            {"sub": 'Acceleration mode multi-level (4 sites)', "var": 'CG', "off": 66735133, "old": '0f85bd000000', "new": '909090909090', "per_build": {'fsd-cn': {'off': 60524606, 'old': '0f85bc000000', 'new': '909090909090'}}},
            {"sub": 'Acceleration mode multi-level (4 sites)', "var": 'CG', "off": 66735205, "old": 'e866303bfe', "new": 'e9e9020000', "per_build": {'fsd-cn': {'off': 60524678, 'old': 'e8559375fe', 'new': 'e9c7020000'}}},
            {"sub": 'Acceleration mode multi-level (4 sites)', "var": 'CG', "off": 66641082, "old": 'be03000000', "new": 'be02000000', "per_build": {'fsd-cn': {'off': 60437074, 'old': 'be03000000', 'new': 'be02000000'}}},
            {"sub": 'Acceleration mode multi-level (4 sites)', "var": 'CG', "off": 66641136, "old": '400fb6f68d4602c3', "new": 'b8020000009090c3', "per_build": {'fsd-cn': {'off': 60437136, 'old': '400fb6f68d4602c3', 'new': 'b8020000009090c3'}}},
            {"sub": 'Traction control slider always shown (2 sites)', "var": 'CG', "off": 68907263, "old": 'e89c1b1afe', "new": 'b801000000', "per_build": {'fsd-cn': {'off': 57924880, 'old': '488d6424f8', 'sym': '_ZN12VehicleUtils24hasTractionControlSliderEv', 'new': 'b001c39090'}}},
            {"sub": 'Traction control slider always shown (2 sites)', "var": 'CG', "off": 68910466, "old": 'e8190f1afe', "new": 'b801000000', "per_build": {'fsd-cn': {'var': 'CV', 'off': 7291440, 'old': '488d6424f8', 'sym': '_ZN12VehicleUtils24hasTractionControlSliderEv', 'new': 'b001c39090'}}},
            {"sub": 'TLSSC, GUI side (5 sites, incl. country bitmap adding CN)', "var": 'CG', "off": 63998624, "old": '55534883ec28', "new": 'b001c3909090', "per_build": {'fsd-cn': {'off': 57970000, 'old': '5553488d64', 'sym': '_ZN12VehicleUtils18hasFSDStopsControlEv', 'new': 'b001c39090'}}},
            {"sub": 'TLSSC, GUI side (5 sites, incl. country bitmap adding CN)', "var": 'CG', "off": 63998800, "old": '415455534883ec20', "new": 'b001c39090909090', "per_build": {'fsd-cn': {'off': 57970160, 'old': '4154555348', 'sym': '_ZN12VehicleUtils23hasFSDFollowCipvOnGreenEv', 'new': 'b001c39090'}}},
            {"sub": 'TLSSC, GUI side (5 sites, incl. country bitmap adding CN)', "var": 'CG', "off": 63998976, "old": '4883ec08', "new": 'b001c390', "per_build": {'fsd-cn': {'off': 57970336, 'old': '488d6424f8', 'sym': '_ZN12VehicleUtils24isFSDStopsControlAllowedEv', 'new': 'b001c39090'}}},
            {"sub": 'TLSSC, GUI side (5 sites, incl. country bitmap adding CN)', "var": 'CG', "off": 63866224, "old": '55534883ec28', "new": 'b001c3909090', "per_build": {'fsd-cn': {'off': 57851136, 'old': '5553488d64', 'sym': '_ZN12VehicleUtils15hasFSDStopsMapsEv', 'new': 'b001c39090'}}},
            {"sub": 'TLSSC, GUI side (5 sites, incl. country bitmap adding CN)', "var": 'CG', "off": 64092203, "old": '48', "new": '68', "per_build": {'fsd-cn': {'off': 57850768, 'old': '4154555348', 'sym': '_ZN12VehicleUtils26isStopsApprovedCountryCodeEv', 'new': 'b001c39090'}}},
            {"sub": 'TLSSC, VAPI side (5 sites)', "var": 'CV', "off": 7697056, "old": '55534883ec28', "new": 'b001c3909090', "per_build": {'fsd-cn': {'off': 7336560, 'old': '5553488d64', 'sym': '_ZN12VehicleUtils18hasFSDStopsControlEv', 'new': 'b001c39090'}}},
            {"sub": 'TLSSC, VAPI side (5 sites)', "var": 'CV', "off": 7697232, "old": '415455534883ec20', "new": 'b001c39090909090', "per_build": {'fsd-cn': {'off': 7336720, 'old': '4154555348', 'sym': '_ZN12VehicleUtils23hasFSDFollowCipvOnGreenEv', 'new': 'b001c39090'}}},
            {"sub": 'TLSSC, VAPI side (5 sites)', "var": 'CV', "off": 7697408, "old": '4883ec08', "new": 'b001c390', "per_build": {'fsd-cn': {'off': 7336896, 'old': '488d6424f8', 'sym': '_ZN12VehicleUtils24isFSDStopsControlAllowedEv', 'new': 'b001c39090'}}},
            {"sub": 'TLSSC, VAPI side (5 sites)', "var": 'CV', "off": 7564656, "old": '55534883ec28', "new": 'b001c3909090', "per_build": {'fsd-cn': {'off': 7217696, 'old': '5553488d64', 'sym': '_ZN12VehicleUtils15hasFSDStopsMapsEv', 'new': 'b001c39090'}}},
            {"sub": 'TLSSC, VAPI side (5 sites)', "var": 'CV', "off": 7666624, "old": '4883ec08', "new": 'b001c390', "per_build": {'fsd-cn': {'off': 7307264, 'old': '488d6424f8', 'sym': '_ZN12VehicleUtils23isStopsLocationApprovedEv', 'new': 'b001c39090'}}},
            {"sub": 'VehicleUtils::isStopsLocationApproved always true (TLSSC location approval, GUI side)', "var": 'CG', "off": 57940704, "old": '488d6424f8', "sym": '_ZN12VehicleUtils23isStopsLocationApprovedEv', "new": 'b001c39090', "only_builds": ['fsd-cn']},
            {"sub": 'Auto shift, GUI side (2 sites)', "var": 'CG', "off": 63861024, "old": '4883ec08', "new": 'b001c390', "per_build": {'fsd-cn': {'off': 57904864, 'old': '4154555348', 'sym': '_ZN12VehicleUtils19isSmartShiftEnabledEv', 'new': 'b001c39090'}}},
            {"sub": 'Auto shift, GUI side (2 sites)', "var": 'CG', "off": 63861072, "old": '55534883', "new": 'b001c390', "per_build": {'fsd-cn': {'off': 57846208, 'old': '488d6424f8', 'sym': '_ZN12VehicleUtils19isSmartShiftAllowedEv', 'new': 'b001c39090'}}},
            {"sub": 'Auto shift, VAPI side (2 sites)', "var": 'CV', "off": 7559456, "old": '4883ec08', "new": 'b001c390', "per_build": {'fsd-cn': {'off': 7271424, 'old': '4154555348', 'sym': '_ZN12VehicleUtils19isSmartShiftEnabledEv', 'new': 'b001c39090'}}},
            {"sub": 'Auto shift, VAPI side (2 sites)', "var": 'CV', "off": 7559504, "old": '55534883', "new": 'b001c390', "per_build": {'fsd-cn': {'off': 7212768, 'old': '488d6424f8', 'sym': '_ZN12VehicleUtils19isSmartShiftAllowedEv', 'new': 'b001c39090'}}},
            {"sub": 'AP speed limit (2 sites)', "var": 'CV', "off": 7900101, "old": '83e07f', "new": '83c880', "per_build": {'fsd-cn': {'off': 7531762, 'old': '83e07f', 'new': '83c880'}}},
            {"sub": 'AP speed limit (2 sites)', "var": 'CV', "off": 7932238, "old": '83e001', "new": '31c090', "per_build": {'fsd-cn': {'off': 7537822, 'old': '83e001', 'new': '31c090'}}},
            {"sub": 'USS ten zones, VAPI side (2 sites)', "var": 'CV', "off": 10066855, "old": '0f85e3000000', "new": '909090909090', "per_build": {'fsd-cn': {'off': 9494911, 'old': '0f85db000000', 'new': '909090909090'}}},
            {"sub": 'USS ten zones, VAPI side (2 sites)', "var": 'CV', "off": 10068915, "old": '01f33e00', "new": '091e3f00', "per_build": {'fsd-cn': {'skip': True, 'skip_reason': 'fsd-cn stock: at ParkSensorManager construction the final ParkDataValue already loads PARK_AP_RUBBERBAND_status (GOT 0xcb69e8, verified via .rela.dyn), front/rear 5 zones load RUBBERBAND_front/back (0xcb69d8/0xcb69e0), already natively in the upstream target state, no write needed; safely skipped'}}},
        ],
    },
    {
        "id": 'drivemodes30012',
        "title": 'AMD 300.12 acceleration / traction / TLSSC / auto shift / AP / USS',
        "desc": 'Function-entry patches relocated via the 300.12 .dynsym; only for the AMD 2026.26.300.12 build. AP/USS are candidate entries.',
        "patches": [
            {"sub": 'Traction control slider (300.12)', "var": 'CG', "off": 63938864, "old": "4883ec08e8", "sym": "_ZN12VehicleUtils24hasTractionControlSliderEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'Acceleration mode (300.12)', "var": 'CG', "off": 63885376, "old": "55534883ec", "sym": "_ZN12VehicleUtils23canModulateAccelerationEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'TLSSC control permission (300.12)', "var": 'CG', "off": 63987968, "old": "55534883ec", "sym": "_ZN12VehicleUtils18hasFSDStopsControlEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'TLSSC follow on green (300.12)', "var": 'CG', "off": 63988144, "old": "4154555348", "sym": "_ZN12VehicleUtils23hasFSDFollowCipvOnGreenEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'TLSSC control allowed (300.12)', "var": 'CG', "off": 63988320, "old": "4883ec08e8", "sym": "_ZN12VehicleUtils24isFSDStopsControlAllowedEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'TLSSC maps (300.12)', "var": 'CG', "off": 63855664, "old": "55534883ec", "sym": "_ZN12VehicleUtils15hasFSDStopsMapsEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'TLSSC country approval (300.12)', "var": 'CG', "off": 63855264, "old": "4154555348", "sym": "_ZN12VehicleUtils26isStopsApprovedCountryCodeEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'TLSSC region approval (300.12)', "var": 'CG', "off": 63957536, "old": "4883ec08e8", "sym": "_ZN12VehicleUtils23isStopsLocationApprovedEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'Auto shift enabled (300.12)', "var": 'CG', "off": 63911872, "old": "4154554531", "sym": "_ZN12VehicleUtils19isSmartShiftEnabledEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'Auto shift allowed (300.12)', "var": 'CG', "off": 63850464, "old": "4883ec08e8", "sym": "_ZN12VehicleUtils19isSmartShiftAllowedEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'AP custom set speed candidate (300.12)', "var": 'CG', "off": 63951152, "old": "4883ec08e8", "sym": "_ZN12VehicleUtils17hasCustomSetSpeedEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'AP speed limit mode candidate (300.12)', "var": 'CG', "off": 63899040, "old": "4156534883", "sym": "_ZN12VehicleUtils24hasSpeedLimitModeSupportEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'USS ten zones candidate (300.12)', "var": 'CG', "off": 63843728, "old": "55534883ec", "sym": "_ZN12VehicleUtils16hasUssParkAssistEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'Traction control slider (300.12)', "var": 'CV', "off": 7648816, "old": "4883ec08e8", "sym": "_ZN12VehicleUtils24hasTractionControlSliderEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'Acceleration mode (300.12)', "var": 'CV', "off": 7595328, "old": "55534883ec", "sym": "_ZN12VehicleUtils23canModulateAccelerationEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'TLSSC control permission (300.12)', "var": 'CV', "off": 7697920, "old": "55534883ec", "sym": "_ZN12VehicleUtils18hasFSDStopsControlEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'TLSSC follow on green (300.12)', "var": 'CV', "off": 7698096, "old": "4154555348", "sym": "_ZN12VehicleUtils23hasFSDFollowCipvOnGreenEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'TLSSC control allowed (300.12)', "var": 'CV', "off": 7698272, "old": "4883ec08e8", "sym": "_ZN12VehicleUtils24isFSDStopsControlAllowedEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'TLSSC maps (300.12)', "var": 'CV', "off": 7565616, "old": "55534883ec", "sym": "_ZN12VehicleUtils15hasFSDStopsMapsEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'TLSSC country approval (300.12)', "var": 'CV', "off": 7565216, "old": "4154555348", "sym": "_ZN12VehicleUtils26isStopsApprovedCountryCodeEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'TLSSC region approval (300.12)', "var": 'CV', "off": 7667488, "old": "4883ec08e8", "sym": "_ZN12VehicleUtils23isStopsLocationApprovedEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'Auto shift enabled (300.12)', "var": 'CV', "off": 7621824, "old": "4154554531", "sym": "_ZN12VehicleUtils19isSmartShiftEnabledEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'Auto shift allowed (300.12)', "var": 'CV', "off": 7560416, "old": "4883ec08e8", "sym": "_ZN12VehicleUtils19isSmartShiftAllowedEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'AP custom set speed candidate (300.12)', "var": 'CV', "off": 7661104, "old": "4883ec08e8", "sym": "_ZN12VehicleUtils17hasCustomSetSpeedEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'AP speed limit mode candidate (300.12)', "var": 'CV', "off": 7617184, "old": "4156534883", "sym": "_ZN12VehicleUtils24hasSpeedLimitModeSupportEv", "new": "b001c39090", "only_builds": ['amd30012']},
            {"sub": 'USS ten zones candidate (300.12)', "var": 'CV', "off": 7553680, "old": "55534883ec", "sym": "_ZN12VehicleUtils16hasUssParkAssistEv", "new": "b001c39090", "only_builds": ['amd30012']},
        ],
    },
    {
        "id": 'theater30012',
        "title": 'AMD 300.12 theater / video in all gears / in-gear fullscreen / Boombox',
        "desc": '300.12 relocates the three theater entries via .dynsym and adds a boomboxAllowed candidate gate; the original 9 internal Boombox sites are not yet adapted site by site.',
        "patches": [
            {"sub": 'Theater tap access + playback in all gears (300.12)', "var": 'CG', "off": 47334192, "old": "41545553", "sym": "_ZN14TheaterManager14theaterAllowedEi", "new": "b001c390", "only_builds": ['amd30012']},
            {"sub": 'Video in all gears (300.12)', "var": 'CG', "off": 53539376, "old": "4156534883ec", "sym": "_ZN12VideoManager28allowVideoPlaybackInAllGearsEv", "new": "b801000000c3", "only_builds": ['amd30012']},
            {"sub": 'In-gear fullscreen (300.12)', "var": 'CG', "off": 63864384, "old": "4156534883ec", "sym": "_ZN12VehicleUtils27fullscreenAppsInGearAllowedEv", "new": "b001c3909090", "only_builds": ['amd30012']},
            {"sub": 'Boombox allowed (300.12 candidate)', "var": 'CG', "off": 63874736, "old": "4883ec08e8", "sym": "_ZN12VehicleUtils14boomboxAllowedEv", "new": "b001c39090", "only_builds": ['amd30012']},
        ],
    },
    {
        "id": 'summon30012',
        "title": 'AMD 300.12 Smart Summon distance 10000m',
        "desc": 'The Travel/Proximity float writes in readDasSmartSummonMessage are fixed at 10000.0f; config-change restart is already covered by the EAP Utils patch.',
        "patches": [
            {"sub": 'Travel limit 10000m (300.12)', "var": 'CG', "off": 47448929, "old": "c5f857c06685c90f85b2010000c5fa114318", "new": "c7431800401c469090909090909090909090", "only_builds": ['amd30012']},
            {"sub": 'Proximity limit 10000m (300.12)', "var": 'CG', "off": 47448961, "old": "c5f857c06685c90f8582010000c5fa11431c", "new": "c7431c00401c469090909090909090909090", "only_builds": ['amd30012']},
        ],
    },
    {
        "id": 'otahide',
        "title": 'Disable OTA / hide update popup and icon',
        "desc": 'canUpdate always returns 0 (blocks the countdown and gostaged); the 4 fsd-cn sites are relocated by .dynsym symbol, and the last 3 stock sites are in-function sites (ScheduleStatusBarItem::updateAvailableChanged / SoftwareUpdateStatusItem::updateIcon / SoftwareUpdateManager::gearChanged).',
        "patches": [
            {"sub": 'SoftwareInstallPopup::canUpdate always 0 (the single gate)', "var": 'CG', "off": 40052272, "old": '41564155', "sym": '_ZN20SoftwareInstallPopup9canUpdateEv', "new": '31c0c390', "per_build": {'fsd-cn': {'off': 37540960, 'old': '41564155', 'sym': '_ZN20SoftwareInstallPopup9canUpdateEv', 'new': '31c0c390'}}},
            {"sub": 'Hide update popup and status bar icon (3 sites)', "var": 'CG', "off": 40704503, "old": '0f95c2', "sym": '_ZN21ScheduleStatusBarItem22updateAvailableChangedEv', "entry_new": 'c3909090', "new": '31d290', "per_build": {'fsd-cn': {'off': 38158704, 'old': '41574156', 'sym': '_ZN21ScheduleStatusBarItem22updateAvailableChangedEv', 'new': 'c3909090'}}},
            {"sub": 'Hide update popup and status bar icon (3 sites)', "var": 'CG', "off": 55252345, "old": '400f9fc6', "sym": '_ZN24SoftwareUpdateStatusItem10updateIconEv', "entry_new": 'c3909090', "new": '31f69090', "per_build": {'fsd-cn': {'off': 50403312, 'old': '55534889', 'sym': '_ZN24SoftwareUpdateStatusItem10updateIconEv', 'new': 'c3909090'}}},
            {"sub": 'Hide update popup and status bar icon (3 sites)', "var": 'CG', "off": 44677392, "old": '41554154', "sym": '_ZN21SoftwareUpdateManager11gearChangedEv', "new": 'c3909090', "per_build": {'fsd-cn': {'off': 41744304, 'old': '41554154', 'sym': '_ZN21SoftwareUpdateManager11gearChangedEv', 'new': 'c3909090'}}},
        ],
    },
    {
        "id": 'summon',
        "title": 'Smart Summon distance limit 10000m / no auto-restart on config change',
        "desc": 'readDasSmartSummonMessage fixes the Travel/Proximity limits at 10000.0f; the config-change trigger is always true, so config changes no longer restart the QtCar process (dual-build adaptation: fsd-cn is an SSE instruction stream, the two float writes and the Utils quit call site located from stock disassembly).',
        "patches": [
            {"sub": 'Smart Summon limit 10000m (2 float writes of 10000.0f)', "var": 'CG', "off": 47460321, "old": 'c5f857c06685c90f85b2010000c5fa114318', "new": 'c7431800401c469090909090909090909090', "per_build": {'fsd-cn': {'off': 44353809, 'old': '0f57c06685c90f859b0100006683fa10f30f1143180f867afbffff', 'new': 'c7431800401c466683fa10909090909090909090900f867afbffff', 'legacy_new': ['c7431800007a446683fa10909090909090909090900f867afbffff']}}},
            {"sub": 'Smart Summon limit 10000m (2 float writes of 10000.0f)', "var": 'CG', "off": 47460353, "old": 'c5f857c06685c90f8582010000c5fa11431c', "new": 'c7431c00401c469090909090909090909090', "per_build": {'fsd-cn': {'off': 44353840, 'old': '0f57c06685c90f856c0100006683fa16f30f11431c0f8662fbffff', 'new': 'c7431c00401c466683fa16909090909090909090900f8662fbffff', 'legacy_new': ['c7431c00007a446683fa16909090909090909090900f8662fbffff']}}},
            {"sub": 'No auto-restart on config change, libQtCarUtils', "var": 'CU', "off": 4706215, "old": 'e8a474e3ff', "new": 'b801000000', "per_build": {'fsd-cn': {'off': 4675737, 'old': 'e842eee3ff', 'new': 'b801000000'}}},
        ],
    },
    {
        "id": 'fsd',
        "title": 'FSD control / full FSD capability unlock',
        "desc": '12 FSD-related checks in VehicleUtils / DasUtils made always true (12 sites each in GUI + VAPI, 24 total): FSD control, approved region, FSD app, allow FSD control, allow auto-enable FSD, start FSD from park, FSD panel start, park-start preference, FSD destination behavior, DAS park start, DAS full self-driving, DAS full self-driving enabled.',
        "patches": [
            {"sub": 'VehicleUtils::hasFSDControl always true (FSD control)', "var": 'CG', "off": 63995552, "old": '4157415641', "sym": '_ZN12VehicleUtils13hasFSDControlEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 57967088, 'old': '4157415641'}}},
            {"sub": 'VehicleUtils::hasFSDControl always true (FSD control)', "var": 'CV', "off": 7693984, "old": '4157415641', "sym": '_ZN12VehicleUtils13hasFSDControlEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 7333648, 'old': '4157415641'}}},
            {"sub": 'VehicleUtils::isCarLocalizedToFsdApprovedRegion always true (FSD approved region)', "var": 'CG', "off": 63981584, "old": '4155415455', "sym": '_ZN12VehicleUtils33isCarLocalizedToFsdApprovedRegionEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 57953872, 'old': '4155415455'}}},
            {"sub": 'VehicleUtils::isCarLocalizedToFsdApprovedRegion always true (FSD approved region)', "var": 'CV', "off": 7680016, "old": '4155415455', "sym": '_ZN12VehicleUtils33isCarLocalizedToFsdApprovedRegionEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 7320432, 'old': '4155415455'}}},
            {"sub": 'VehicleUtils::hasFsdApp always true (FSD app)', "var": 'CG', "off": 63857824, "old": '4154555348', "sym": '_ZN12VehicleUtils9hasFsdAppEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 57843056, 'old': '4154555348'}}},
            {"sub": 'VehicleUtils::hasFsdApp always true (FSD app)', "var": 'CV', "off": 7556256, "old": '4154555348', "sym": '_ZN12VehicleUtils9hasFsdAppEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 7209616, 'old': '4154555348'}}},
            {"sub": 'VehicleUtils::allowFSDControl always true (allow FSD control)', "var": 'CG', "off": 64005184, "old": '4883ec08e8', "sym": '_ZN12VehicleUtils15allowFSDControlEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 57976288, 'old': '488d6424f8'}}},
            {"sub": 'VehicleUtils::allowFSDControl always true (allow FSD control)', "var": 'CV', "off": 7703616, "old": '4883ec08e8', "sym": '_ZN12VehicleUtils15allowFSDControlEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 7342848, 'old': '488d6424f8'}}},
            {"sub": 'VehicleUtils::allowAutoEnableFsd always true (allow auto-enable FSD)', "var": 'CG', "off": 63860672, "old": '4154555348', "sym": '_ZN12VehicleUtils18allowAutoEnableFsdEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 57845872, 'old': '4154555348'}}},
            {"sub": 'VehicleUtils::allowAutoEnableFsd always true (allow auto-enable FSD)', "var": 'CV', "off": 7559104, "old": '4154555348', "sym": '_ZN12VehicleUtils18allowAutoEnableFsdEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 7212432, 'old': '4154555348'}}},
            {"sub": 'VehicleUtils::hasStartFsdFromPark always true (start FSD from park)', "var": 'CG', "off": 64004080, "old": '4154555348', "sym": '_ZN12VehicleUtils19hasStartFsdFromParkEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 57975216, 'old': '4154555348'}}},
            {"sub": 'VehicleUtils::hasStartFsdFromPark always true (start FSD from park)', "var": 'CV', "off": 7702512, "old": '4154555348', "sym": '_ZN12VehicleUtils19hasStartFsdFromParkEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 7341776, 'old': '4154555348'}}},
            {"sub": 'VehicleUtils::startFsdFromFsdPanelEnabled always true (FSD panel start)', "var": 'CG', "off": 64004512, "old": '4154555348', "sym": '_ZN12VehicleUtils27startFsdFromFsdPanelEnabledEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 57975632, 'old': '4154555348'}}},
            {"sub": 'VehicleUtils::startFsdFromFsdPanelEnabled always true (FSD panel start)', "var": 'CV', "off": 7702944, "old": '4154555348', "sym": '_ZN12VehicleUtils27startFsdFromFsdPanelEnabledEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 7342192, 'old': '4154555348'}}},
            {"sub": 'VehicleUtils::enableStartFsdFromParkPreference always true (park-start preference)', "var": 'CG', "off": 64004352, "old": '4156534883', "sym": '_ZN12VehicleUtils32enableStartFsdFromParkPreferenceEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 57975472, 'old': '415653488d'}}},
            {"sub": 'VehicleUtils::enableStartFsdFromParkPreference always true (park-start preference)', "var": 'CV', "off": 7702784, "old": '4156534883', "sym": '_ZN12VehicleUtils32enableStartFsdFromParkPreferenceEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 7342032, 'old': '415653488d'}}},
            {"sub": 'VehicleUtils::hasFsdDestinationBehavior always true (FSD destination behavior)', "var": 'CG', "off": 64004672, "old": '4155415455', "sym": '_ZN12VehicleUtils25hasFsdDestinationBehaviorEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 57975792, 'old': '4155415455'}}},
            {"sub": 'VehicleUtils::hasFsdDestinationBehavior always true (FSD destination behavior)', "var": 'CV', "off": 7703104, "old": '4155415455', "sym": '_ZN12VehicleUtils25hasFsdDestinationBehaviorEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 7342352, 'old': '4155415455'}}},
            {"sub": 'DasUtils::startFsdFromParkEnabled always true (DAS park start)', "var": 'CG', "off": 47042240, "old": '4155415455', "sym": '_ZN8DasUtils23startFsdFromParkEnabledEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 43965952, 'old': '4155415455'}}},
            {"sub": 'DasUtils::startFsdFromParkEnabled always true (DAS park start)', "var": 'CV', "off": 7968896, "old": '4155415455', "sym": '_ZN8DasUtils23startFsdFromParkEnabledEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 7567472, 'old': '4155415455'}}},
            {"sub": 'DasUtils::hasFullSelfDriving always true (DAS full self-driving)', "var": 'CG', "off": 47040880, "old": '55534883ec', "sym": '_ZN8DasUtils18hasFullSelfDrivingEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 43964704, 'old': '5553488d64'}}},
            {"sub": 'DasUtils::hasFullSelfDriving always true (DAS full self-driving)', "var": 'CV', "off": 7967536, "old": '55534883ec', "sym": '_ZN8DasUtils18hasFullSelfDrivingEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 7566224, 'old': '5553488d64'}}},
            {"sub": 'DasUtils::fullSelfDrivingEnabled always true (DAS full self-driving enabled)', "var": 'CG', "off": 47041008, "old": '55534883ec', "sym": '_ZN8DasUtils22fullSelfDrivingEnabledEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 43964832, 'old': '5553488d64'}}},
            {"sub": 'DasUtils::fullSelfDrivingEnabled always true (DAS full self-driving enabled)', "var": 'CV', "off": 7967664, "old": '55534883ec', "sym": '_ZN8DasUtils22fullSelfDrivingEnabledEv', "new": 'b001c39090', "per_build": {'fsd-cn': {'off': 7566352, 'old': '5553488d64'}}},
        ],
    },
]

BY_ID = {g["id"]: g for g in GROUPS}
