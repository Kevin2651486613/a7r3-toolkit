"""Cross-platform host unit test runner for A7R3 fastboot stage 2."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

STAGE2 = Path(__file__).resolve().parents[1]


def find_host_cc():
    for candidate in (
        os.environ.get('HOST_CC'),
        r'D:\Programing\mingw64\bin\clang.exe',
        shutil.which('clang'),
        shutil.which('gcc'),
    ):
        if candidate and Path(candidate).exists():
            return str(candidate)
    raise FileNotFoundError('No host C compiler (clang/gcc) found')


def supports_ubsan(cc: str, workdir: Path) -> bool:
    probe_c = workdir / 'ubsan_probe.c'
    probe_exe = workdir / ('ubsan_probe.exe' if os.name == 'nt' else 'ubsan_probe')
    probe_c.write_text('int f(int *p) { return *p; }\nint main(void) { int x = 0; return f(&x); }\n', encoding='utf-8')
    res = subprocess.run(
        [cc, '-O1', '-fsanitize=undefined', '-fno-sanitize-recover=all',
         str(probe_c), '-o', str(probe_exe)],
        capture_output=True, text=True,
    )
    return res.returncode == 0


def run():
    cc = find_host_cc()
    py = sys.executable
    with tempfile.TemporaryDirectory(prefix='a7r3-stage2-tests-') as tmp:
        workdir = Path(tmp)
        san = ['-fsanitize=undefined', '-fno-sanitize-recover=all'] if supports_ubsan(cc, workdir) else []
        ext = '.exe' if os.name == 'nt' else ''
        common = [
            cc, '-std=gnu11', '-O1', *san,
            '-DHAVE_FETCH=1', '-DDL_BUF_ADDR=host_dl_buf',
            '-include', 'tests/host_io.h', '-Itests', '-Iinclude',
        ]
        jobs = [
            ('partition', [*common, 'tests/partition_test.c', 'tests/optlog_stubs.c']),
            ('sdhci',     [*common, 'tests/sdhci_test.c', 'tests/optlog_stubs.c']),
            ('fb_flash',  [*common, '-DHAVE_FLASH=1', 'tests/fb_test.c', 'tests/optlog_stubs.c']),
            ('sparse',    [*common, '-DHAVE_FLASH=1', 'tests/sparse_test.c', 'tests/optlog_stubs.c']),
        ]
        for name, cmd in jobs:
            exe = workdir / f'{name}{ext}'
            subprocess.run([*cmd, '-o', str(exe)], cwd=STAGE2, check=True)
            subprocess.run([str(exe)], cwd=STAGE2, check=True)

    for test_py in ('test_bootstrap.py', 'test_release.py', 'test_recovery.py', 'test_inject_payload.py'):
        print(f'=== {test_py} ===', flush=True)
        subprocess.run([py, '-B', str(STAGE2 / 'tests' / test_py)], check=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(run())
