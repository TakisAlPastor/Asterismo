# Changelog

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
