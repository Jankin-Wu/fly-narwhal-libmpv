# Simple entry points for the macOS arm64 libmpv gpu-next pipeline.
.PHONY: build verify clean

build:
	scripts/build-macos-gpu-next.sh

verify: build
	scripts/verify-macos-gpu-next.sh out/libmpv-xcframeworks-current

clean:
	rm -rf out
