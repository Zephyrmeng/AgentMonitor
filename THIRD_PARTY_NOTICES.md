# Third-Party Notices

Agent Monitor itself is licensed under the [MIT License](LICENSE).
Binary distributions (Android APKs, Python wheels, and container images) bundle or depend on third-party open-source components governed by their respective licenses. Gradle packaging does not apply global `META-INF/**` exclusions so upstream license and `NOTICE` files shipped inside Maven artifacts remain intact; each GitHub Release includes `LICENSE`, this notice file, and `SHA256SUMS.txt`.

## Android Runtime Dependencies

| Component | Coordinates / Upstream | License | Notes |
| --- | --- | --- | --- |
| AndroidX & Jetpack Compose (UI, Foundation, Material3, Core KTX, Activity, Lifecycle, Glance AppWidget) | `androidx.*` (https://developer.android.com/jetpack) | Apache-2.0 | Resolved runtime versions are verified against `releaseRuntimeClasspath`. |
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

## Development & Test-Only Dependencies (Not Shipped in Release Binaries)

| Component | Scope | License |
| --- | --- | --- |
| JUnit 4 (`junit:junit`) | Android JVM unit tests (`testImplementation`) | EPL-1.0 |
| pytest | Python test suite (`dev`) | MIT |
| jsonschema | Python schema validation tests (`dev`) | MIT |

## Attribution & Clean-Room Note

Architectural ideas for read-only liveness probing, sanitized activity categories, quota summaries, and terminal QR pairing were independently designed and implemented from scratch in this repository without copying external GPL/LGPL source code, icons, or assets.
