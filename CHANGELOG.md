# Changelog

## [0.3.1](https://github.com/TakisAlPastor/Asterismo/compare/v0.3.0...v0.3.1) (2027-01-02)


### Performance Improvements

* **packaging:** optimize release bundle size by dropping scipy, pruning Qt6, and upgrading compression ([#33](https://github.com/TakisAlPastor/Asterismo/issues/33)) ([74b1b99](https://github.com/TakisAlPastor/Asterismo/commit/74b1b999b96249bca7bb0b15a42ebe27f514b018))


### Bug Fixes

* **ui:** stabilize live library tree refreshes and prevent hover SIGSEGV ([#35](https://github.com/TakisAlPastor/Asterismo/issues/35)) ([4dcca6c](https://github.com/TakisAlPastor/Asterismo/commit/4dcca6c773f61c330be397452f1cfa067e4c9318))
* **ui:** stabilize scanner candidate table state across refreshes ([#36](https://github.com/TakisAlPastor/Asterismo/issues/36)) ([229f9e3](https://github.com/TakisAlPastor/Asterismo/commit/229f9e34687254e617ad73cc34e18f69457c9b1d))

## [0.3.0](https://github.com/TakisAlPastor/Asterismo/compare/v0.2.1...v0.3.0) (2026-12-29)


### Features

* **harvester:** add resilient downloads, deferred retries, and partial harvest recovery ([#28](https://github.com/TakisAlPastor/Asterismo/issues/28)) ([b2da383](https://github.com/TakisAlPastor/Asterismo/commit/b2da38351541b63974d8b07e60a11ad63aed98c6))
* **harvester:** add YouTube channel discovery, offline EJS/JS runtime support, and live progress UI ([#29](https://github.com/TakisAlPastor/Asterismo/issues/29)) ([1733ca2](https://github.com/TakisAlPastor/Asterismo/commit/1733ca2ed90c1b5553aa49c23f6046caaee3dd19))
* **notifications:** consolidate Discord scan alerts into per-candidate hybrid summaries ([#26](https://github.com/TakisAlPastor/Asterismo/issues/26)) ([748c7a7](https://github.com/TakisAlPastor/Asterismo/commit/748c7a72b690804dd3d12dd7b195247fb394522f))
* **ui:** add hierarchical database explorer for Scanner and Database Catalog ([#30](https://github.com/TakisAlPastor/Asterismo/issues/30)) ([325f157](https://github.com/TakisAlPastor/Asterismo/commit/325f1572fc42ec7b12ee39abf5f2c382ae7a95da))


### Bug Fixes

* **release:** sync APP_VERSION with pyproject.toml on automated releases ([#31](https://github.com/TakisAlPastor/Asterismo/issues/31)) ([dfc526e](https://github.com/TakisAlPastor/Asterismo/commit/dfc526e4837f38456cf46573150ea9c4041b1f31))

## [0.2.1](https://github.com/TakisAlPastor/Asterismo/compare/v0.2.0...v0.2.1) (2026-12-26)


### Bug Fixes

* **ui:** eliminate PySide6 QThread worker destructor AB-BA deadlock ([#23](https://github.com/TakisAlPastor/Asterismo/issues/23)) ([5a6c2e5](https://github.com/TakisAlPastor/Asterismo/commit/5a6c2e5898ad5671fb51d3ad261d216c8f25bae0))

## [0.2.0](https://github.com/TakisAlPastor/Asterismo/compare/v0.1.0...v0.2.0) (2026-12-24)


### Features

* **settings:** add inline save feedback, credential badges, and async webhook test ([#14](https://github.com/TakisAlPastor/Asterismo/issues/14)) ([95ee45e](https://github.com/TakisAlPastor/Asterismo/commit/95ee45e76bd0f78cd9814fc9a0d5fc46924f6e77))
* **ui:** animate collapsible option drawers with chevron indicators ([#15](https://github.com/TakisAlPastor/Asterismo/issues/15)) ([2693d39](https://github.com/TakisAlPastor/Asterismo/commit/2693d394c02e39569525c414b4fc1a479b61a84e))


### Performance Improvements

* **fingerprinter:** add metadata-only .pklz inspection and cross-service memory hygiene ([#20](https://github.com/TakisAlPastor/Asterismo/issues/20)) ([1ee80a9](https://github.com/TakisAlPastor/Asterismo/commit/1ee80a958348d8bc5093f3756e74e0c68e28f498))
* **fingerprinter:** bound PKLZ builder memory to a single HashTable ([#19](https://github.com/TakisAlPastor/Asterismo/issues/19)) ([bc61e55](https://github.com/TakisAlPastor/Asterismo/commit/bc61e55f1d860989206a417291cbfe4dd637edd8))
* **matcher:** stream gzip .pklz loads and size match hits exactly ([#17](https://github.com/TakisAlPastor/Asterismo/issues/17)) ([864e6d7](https://github.com/TakisAlPastor/Asterismo/commit/864e6d759e428f9d52e2b0983583101155c37e66))
* **matcher:** stream Long Scan PCM variations and compact STFT landmark extraction ([#18](https://github.com/TakisAlPastor/Asterismo/issues/18)) ([a446e79](https://github.com/TakisAlPastor/Asterismo/commit/a446e79b75ceb06371efee921840014afc626f55))


### Bug Fixes

* **catalog:** stream indexed pklz databases to UI in real time ([#13](https://github.com/TakisAlPastor/Asterismo/issues/13)) ([23d9b07](https://github.com/TakisAlPastor/Asterismo/commit/23d9b07a187f71de3e1b29d4d950c62a88b62fcc))
* **scanner:** report granular scan progress and visible phase status ([#11](https://github.com/TakisAlPastor/Asterismo/issues/11)) ([0c1b67e](https://github.com/TakisAlPastor/Asterismo/commit/0c1b67e247c33ca0afb227f0352841576985a17d))
