#!/bin/sh
# Runs the plugin tests that need neither Lightroom nor Photoshop.
set -eu
here=$(cd "$(dirname "$0")" && pwd)

if ! command -v luajit >/dev/null 2>&1; then
  echo "luajit is missing (macOS: brew install luajit)" >&2
  exit 1
fi
if ! command -v node >/dev/null 2>&1; then
  echo "node is missing (macOS: brew install node)" >&2
  exit 1
fi

echo "== Lightroom (Lua 5.1 through LuaJIT)"
(cd "$here/lightroom/tests" && luajit run.lua)

echo "== Photoshop (Node's test runner)"
(cd "$here/photoshop" && node --test tests/*.test.js)
