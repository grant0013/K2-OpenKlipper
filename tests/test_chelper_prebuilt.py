# The K2 has no compiler and runs the c_helper.so in the repo: it must have
# been built from the C sources beside it (tools/release/build_chelper.sh).
import hashlib
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CHELPER = os.path.join(HERE, '..', 'klippy', 'chelper')
RECORD = os.path.join(CHELPER, 'c_helper.sha256')


def digest():
    h = hashlib.sha256()
    for name in sorted(os.listdir(CHELPER)):
        if name.endswith(('.c', '.h')):
            h.update(name.encode() + b'\0')
            with open(os.path.join(CHELPER, name), 'rb') as f:
                h.update(hashlib.sha256(f.read()).digest())
    return h.hexdigest()


class ChelperTest(unittest.TestCase):
    def test_prebuilt_library_matches_the_sources(self):
        with open(RECORD) as f:
            recorded = f.read().split()[0]
        self.assertEqual(recorded, digest(),
                         "C sources changed: run tools/release/"
                         "build_chelper.sh (needs Docker)")


if __name__ == '__main__':
    if '--record' in sys.argv:
        with open(RECORD, 'w') as f:
            f.write("%s  sources c_helper.so was built from\n" % digest())
    else:
        unittest.main()
