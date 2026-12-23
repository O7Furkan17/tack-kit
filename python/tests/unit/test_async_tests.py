from pathlib import Path

import pytest

CONFTEST = Path(__file__).resolve().parents[1] / "conftest.py"


def test_an_async_test_runs_its_body(pytester: pytest.Pytester) -> None:
    # A hook that skipped the body would let every async test pass.
    pytester.makeconftest(CONFTEST.read_text(encoding="utf-8"))
    pytester.makepyfile(
        """
        import asyncio
        import os
        from unittest import mock

        async def test_passes():
            await asyncio.sleep(0)

        async def test_fails():
            await asyncio.sleep(0)
            assert False

        async def test_takes_a_fixture(tmp_path):
            assert tmp_path.is_dir()

        async def test_keeps_its_default(x=1):
            assert x == 1

        @mock.patch("os.getcwd", return_value="/patched")
        async def test_takes_a_patch(getcwd):
            assert os.getcwd() == "/patched"
            getcwd.assert_called_once()
        """
    )

    result = pytester.runpytest("-p", "no:cacheprovider")

    result.assert_outcomes(passed=4, failed=1)
