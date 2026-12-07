# Third-Party Notices

Agent Monitor itself is licensed under the [MIT License](LICENSE).
Binary distributions (Android APKs, desktop bundles, Python wheels, and container images) bundle or depend on third-party open-source components governed by their respective licenses. Gradle packaging does not apply global `META-INF/**` exclusions so upstream license and `NOTICE` files shipped inside Maven artifacts remain intact; each GitHub Release includes `LICENSE`, this notice file, and `SHA256SUMS.txt`.

## Android Runtime Dependencies

| Component | Coordinates / Upstream | License | Notes |
| --- | --- | --- | --- |
| AndroidX & Jetpack Compose (UI, Foundation, Material3, Core KTX, Activity, Lifecycle, Glance AppWidget) | `androidx.*` (https://developer.android.com/jetpack) | Apache-2.0 | Resolved runtime versions are verified against `releaseRuntimeClasspath`. |
| AndroidX CameraX (Core, Camera2, Lifecycle, View) | `androidx.camera:camera-{core,camera2,lifecycle,view}:1.4.2` (https://developer.android.com/jetpack/androidx/releases/camera) | Apache-2.0 | On-demand, strictly offline in-app QR pairing scanner (zero Google Play Services / ML Kit). |
| ZXing Core | `com.google.zxing:core:3.5.3` (https://github.com/zxing/zxing) | Apache-2.0 | Pure-Java offline QR code decoder paired with CameraX image analysis. |
| Kotlin Standard Library, Coroutines & Serialization | `org.jetbrains.kotlin*`, `org.jetbrains.kotlinx:*` (https://kotlinlang.org) | Apache-2.0 | |
| OkHttp | `com.squareup.okhttp3:okhttp` (https://square.github.io/okhttp/) | Apache-2.0 | Bundles Mozilla Public Suffix List data under **MPL-2.0** (see below). |
| Okio | `com.squareup.okio:okio` (https://square.github.io/okio/) | Apache-2.0 | Direct runtime dependency of OkHttp. |
| Public Suffix List (bundled inside OkHttp) | `okhttp3/internal/publicsuffix/publicsuffixes.gz` (https://publicsuffix.org/) | **MPL-2.0** | Distributed unmodified as packaged in OkHttp; source available at https://github.com/publicsuffix/list. |
| Miuix (community Compose Multiplatform UI library) | `top.yukonga.miuix.kmp:miuix-*` (https://github.com/compose-miuix-ui/miuix) | Apache-2.0 | Independent community library; Agent Monitor is not affiliated with or endorsed by Xiaomi. |
| Gradle Wrapper | `android/gradle/wrapper/gradle-wrapper.jar` (https://gradle.org) | Apache-2.0 | Official Gradle 9.9.3 wrapper verified by SHA-256. |

## Python Relay Runtime Dependencies

| Component | Upstream | License | Notes |
| --- | --- | --- | --- |
| FastAPI | https://github.com/fastapi/fastapi | MIT | |
| Starlette | https://github.com/encode/starlette | BSD-3-Clause | Transitive dependency of FastAPI. |
| Pydantic | https://github.com/pydantic/pydantic | MIT | Transitive dependency of FastAPI. |
| AnyIO | https://github.com/agronholm/anyio | MIT | Transitive dependency of Starlette/HTTPX. |
| Uvicorn | https://github.com/encode/uvicorn | BSD-3-Clause | |
| h11 | https://github.com/python-hyper/h11 | MIT | Transitive dependency of Uvicorn/HTTPX. |
| websockets | https://github.com/python-websockets/websockets | BSD-3-Clause | |
| HTTPX & httpcore | https://github.com/encode/httpx | BSD-3-Clause | |
| certifi | https://github.com/certifi/python-certifi | **MPL-2.0** | Transitive CA bundle dependency of HTTPX; unmodified upstream source available at https://github.com/certifi/python-certifi. |
| typing_extensions | https://github.com/python/typing_extensions | PSF-2.0 | |

## Desktop Runtime and Packaging

| Component | Upstream | License | Notes |
| --- | --- | --- | --- |
| PySide6-Essentials, Shiboken6 & Qt 6 | [Qt for Python](https://doc.qt.io/qtforpython-6/) · [PySide6 source releases](https://download.qt.io/official_releases/QtForPython/pyside6/) · [Qt 6 source archives](https://download.qt.io/official_releases/qt/) · [PySide/Shiboken Git](https://code.qt.io/cgit/pyside/pyside-setup.git/) | LGPL-3.0 | The onedir layout keeps Qt dynamic libraries, plugins, and Python bindings separate and replaceable with compatible builds (macOS: `Contents/Frameworks` & `Contents/Resources`, re-sign locally after replacement; Windows: `AgentMonitor/_internal`). Exact packaged version numbers and version-matched corresponding-source URLs are emitted alongside every desktop build in `LGPL_CORRESPONDING_SOURCES.txt` (verified in `SHA256SUMS.txt`). Full GPL-3.0 and LGPL-3.0 texts ship in `licenses/`. |
| zeroconf | [python-zeroconf](https://github.com/python-zeroconf/python-zeroconf) · [PyPI source distributions](https://pypi.org/project/zeroconf/#history) | LGPL-2.1-or-later | Provides Bonjour-compatible DNS-SD/mDNS. Modules and extensions remain separate in the onedir distribution, with the full upstream LGPL-2.1 license text retained in wheel metadata and the exact version-matched corresponding-source URL recorded in `LGPL_CORRESPONDING_SOURCES.txt`. |
| cryptography | [Cryptography](https://github.com/pyca/cryptography) | Apache-2.0 OR BSD-3-Clause | Official macOS and Windows wheels statically link OpenSSL in the extension. This product includes software developed by the OpenSSL Project for use in the OpenSSL Toolkit. OpenSSL 3.x is distributed under [Apache-2.0](https://www.openssl.org/source/license.html), with its upstream notice in `licenses/OpenSSL-3.txt`. |
| keyring | [Python Keyring](https://github.com/jaraco/keyring) | MIT | Access to operating-system credential backends. |
| PyInstaller | [PyInstaller licensing](https://pyinstaller.org/en/stable/license.html) | GPL-2.0 with bundling exception and Apache-2.0 for designated files | Build-time tool. Its bundled bootloader and runtime support are covered by the upstream exceptions and applicable notices. |

## Development & Test-Only Dependencies (Not Shipped in Release Binaries)

| Component | Scope | License |
| --- | --- | --- |
| JUnit 4 (`junit:junit`) | Android JVM unit tests (`testImplementation`) | EPL-1.0 |
| pytest | Python test suite (`dev`) | MIT |
| jsonschema | Python schema validation tests (`dev`) | MIT |

## Third-Party Brand Marks & Vector Icon References

Android desktop widgets and overview lists render monochrome or brand-colored vector badges strictly for nominative, read-only identification of monitored coding-agent sources. Agent Monitor is an independent project and is not affiliated with, sponsored by, or endorsed by OpenAI, Anthropic, Google, Tencent, Moonshot AI, Z.ai (Zhipu AI), or Alibaba Cloud / Alibaba Group; all trademarks and brand marks remain the property of their respective owners.

| Asset | Brand / Rights Holder | Reference / Notes |
| --- | --- | --- |
| `android/app/src/main/res/drawable/ic_agent_codex.xml` | OpenAI (Codex CLI / Desktop) | Nominative brand mark of OpenAI, Inc. Vector outline referenced from open-source community icon registries (Simple Icons / Iconify, CC0-1.0 / MIT). |
| `android/app/src/main/res/drawable/ic_agent_claude.xml` | Anthropic (Claude Code) | Nominative brand mark of Anthropic, PBC. Vector outline referenced from open-source community icon registries (Simple Icons / Iconify, CC0-1.0 / MIT). |
| `android/app/src/main/res/drawable/ic_agent_antigravity.xml` | Google (Antigravity) | Nominative brand mark of Google LLC, recreated as an Android `VectorDrawable` for read-only session source identification. |
| `android/app/src/main/res/drawable/ic_agent_workbuddy.xml` | Tencent (WorkBuddy) | Nominative brand mark of Tencent Technology (Shenzhen) Company Limited, independently recreated as a simplified Android `VectorDrawable` strictly for read-only session source identification. |
| `android/app/src/main/res/drawable/ic_agent_kimi.xml` | Moonshot AI (Kimi Code) | Nominative brand mark of Moonshot AI, independently recreated as a simplified Android `VectorDrawable` strictly for read-only session source identification. |
| `android/app/src/main/res/drawable/ic_agent_zcode.xml` | Z.ai / Zhipu AI (ZCode) | Nominative brand mark of Beijing Zhipu Huazhang Technology Co., Ltd. (Z.ai), independently recreated as a simplified Android `VectorDrawable` strictly for read-only session source identification. |
| `android/app/src/main/res/drawable/ic_agent_qwen.xml` | Alibaba Cloud / Alibaba Group (Qwen Code) | Nominative brand mark of Alibaba Group / Alibaba Cloud, independently recreated as a simplified Android `VectorDrawable` strictly for read-only session source identification. |
| `android/app/src/main/res/drawable/ic_agent_qoder.xml` | Alibaba Cloud / Alibaba Group (Qoder) | Nominative brand mark of Alibaba Group / Alibaba Cloud (Qoder), independently recreated as a simplified Android `VectorDrawable` strictly for read-only session source identification. |

## Attribution & Clean-Room Note

Architectural ideas for read-only liveness probing, sanitized activity categories, quota summaries, and terminal QR pairing were independently designed and implemented from scratch in this repository without copying external GPL/LGPL source code. Apart from the nominative third-party brand marks listed above, Agent Monitor's own application icon, fallback terminal icon, and system pulse marks are original to this project.
