#!/bin/sh
# Native-build smoke test, run inside the freshly built host image. Forces a
# source build of better-sqlite3 so a missing toolchain fails the image build.
set -eu
dir=$(mktemp -d)
cp /tmp/smoke/package.json /tmp/smoke/package-lock.json "$dir"/
cd "$dir"
npm ci --ignore-scripts
npx node-gyp --version
npm_config_build_from_source=true npm rebuild better-sqlite3
node -e "const D=require('better-sqlite3');const d=new D(':memory:');console.log('better-sqlite3 ok', d.prepare('select sqlite_version() v').get().v)"
