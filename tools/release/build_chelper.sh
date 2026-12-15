#!/bin/sh
# Rebuild klippy/chelper/c_helper.so for the K2 itself (armv7, glibc 2.29).
# The K2 has no compiler, so the library ships prebuilt: run this whenever a
# file in klippy/chelper/*.c or *.h changes. Needs Docker. Debian buster is
# deliberate: newer toolchains need a newer glibc than the K2 has.
set -e
cd "$(dirname "$0")/../../klippy/chelper"
SRC=$(python3 - <<'PY'
import ast
t = ast.parse(open("__init__.py").read())
print(" ".join(next(ast.literal_eval(n.value) for n in t.body
      if isinstance(n, ast.Assign) and n.targets[0].id == "SOURCE_FILES")))
PY
)
docker run --rm -v "$PWD:/work" -w /work debian:buster sh -c "
echo 'deb http://archive.debian.org/debian buster main' > /etc/apt/sources.list
apt-get -o Acquire::Check-Valid-Until=false update -qq
apt-get install -y -qq gcc-arm-linux-gnueabihf >/dev/null 2>&1
arm-linux-gnueabihf-gcc -Wall -g -O2 -shared -fPIC -flto -fwhole-program \
  -fno-use-linker-plugin -o c_helper.so $SRC -lpthread -lm"
python3 ../../tests/test_chelper_prebuilt.py --record
