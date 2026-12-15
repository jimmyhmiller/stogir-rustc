#!/bin/bash
# Pick the same SDK for the plugin, stock controls and Cargo launcher.
# The pinned linker cannot parse the arm64e.x1 stubs in the macOS 27 SDK.
set -eu
sdk=/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk
if [[ -d $sdk ]]; then
    printf '%s\n' "$sdk"
elif [[ -n ${SDKROOT:-} ]]; then
    printf '%s\n' "$SDKROOT"
else
    xcrun --sdk macosx --show-sdk-path
fi
