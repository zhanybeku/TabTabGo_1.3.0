#!/bin/sh
# Builds the recorder and zips it for participants: recorder/tabtabgo-recorder-<version>.zip, holding
# one folder named "TabTab Go Recorder" (the folder participants load in Chrome and must keep).
# Run from anywhere: npm run zip:recorder
set -e
cd "$(dirname "$0")/.."

npm run build:recorder

version=$(node -p "require('./recorder/manifest.json').version")
zipfile="$PWD/recorder/tabtabgo-recorder-$version.zip"
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT

cp -R recorder/dist "$stage/TabTab Go Recorder"
rm -f "$zipfile"
(cd "$stage" && zip -rqX "$zipfile" "TabTab Go Recorder" -x "*.DS_Store")

echo "Wrote recorder/tabtabgo-recorder-$version.zip"
