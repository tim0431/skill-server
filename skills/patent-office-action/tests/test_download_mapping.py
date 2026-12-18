#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fetch_* / map_paragraphs / extract_numbers / patent_api 的单元测试。

约束：
- 仅使用标准库 unittest + unittest.mock，绝不发起真实网络请求（所有 HTTP 调用均被替身）。
- 不读取 config，不使用任何密钥；测试用 Key 均为字面量假值。
"""

import builtins
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import patent_api  # noqa: E402
import fetch_fulltext_md  # noqa: E402
import fetch_family_fulltext  # noqa: E402
import map_paragraphs  # noqa: E402
import extract_numbers  # noqa: E402


# --------------------------------------------------------------------------- #
# 替身与工具
# --------------------------------------------------------------------------- #

class FakeResponse:
    def __init__(self, status_code=200, payload=None, json_error=False):
        self.status_code = status_code
        self._payload = payload
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise ValueError("not json")
        return self._payload


class FakeRequests:
    """记录调用参数的 requests 替身，绝不触网。"""

    def __init__(self, response=None, exception=None):
        self.response = response
        self.exception = exception
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, "kwargs": kwargs})
        if self.exception is not None:
            raise self.exception
        return self.response


@contextmanager
def env_with_key(value):
    # 隔离真实私用配置：原有HTTP测试只使用假环境密钥。
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=True), \
            mock.patch.object(patent_api, "LOCAL_CONFIG", Path(tmp) / "missing.json"):
        if value is not None:
            os.environ[patent_api.ENV_KEY] = value
        yield


def call_request(fake, key="SECRETKEY", method="GET", endpoint="/x", **kwargs):
    with env_with_key(key), mock.patch.object(
            patent_api, "_import_requests", return_value=fake):
        return patent_api._request(method, endpoint, **kwargs)


def capture(func, *args, **kwargs):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = func(*args, **kwargs)
    return code, out.getvalue(), err.getvalue()


# --------------------------------------------------------------------------- #
# Key / 依赖 / 基址
# --------------------------------------------------------------------------- #

class ApiKeyTests(unittest.TestCase):
    def test_missing_key_raises_without_any_request(self):
        fake = FakeRequests(response=FakeResponse(200, {"status": True, "data": []}))
        with env_with_key(None), mock.patch.object(
                patent_api, "_import_requests", return_value=fake):
            with self.assertRaises(patent_api.ConfigError) as ctx:
                patent_api._request("GET", "/x")
        self.assertIn(patent_api.ENV_KEY, str(ctx.exception))
        self.assertEqual(fake.calls, [])

    def test_blank_key_raises_without_any_request(self):
        fake = FakeRequests(response=FakeResponse(200, {"status": True, "data": []}))
        with env_with_key("   "), mock.patch.object(
                patent_api, "_import_requests", return_value=fake):
            with self.assertRaises(patent_api.ConfigError):
                patent_api._request("GET", "/x")
        self.assertEqual(fake.calls, [])

    def test_key_read_from_env_only(self):
        fake = FakeRequests(response=FakeResponse(200, {"status": True, "data": []}))
        call_request(fake)
        headers = fake.calls[0]["kwargs"]["headers"]
        self.assertEqual(headers["Authorization"], "Bearer SECRETKEY")

    def test_no_config_loading_surface(self):
        self.assertFalse(hasattr(patent_api, "CONFIG"))
        self.assertFalse(hasattr(patent_api, "CONFIG_FALLBACK"))
        self.assertFalse(hasattr(patent_api, "load_key"))
        self.assertEqual(patent_api.API_BASE, "https://connect.zhihuiya.com")

    def test_fetch_scripts_do_not_import_requests_at_module_level(self):
        self.assertFalse(hasattr(fetch_fulltext_md, "requests"))
        self.assertFalse(hasattr(fetch_family_fulltext, "requests"))


class DependencyTests(unittest.TestCase):
    def test_missing_requests_gives_clear_error(self):
        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == "requests":
                raise ImportError("No module named 'requests'")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=fake_import):
            with self.assertRaises(patent_api.ConfigError) as ctx:
                patent_api._import_requests()
        self.assertIn("requests", str(ctx.exception))


# --------------------------------------------------------------------------- #
# HTTP 行为
# --------------------------------------------------------------------------- #

class HttpBehaviourTests(unittest.TestCase):
    def test_redirect_rejected_and_not_followed(self):
        fake = FakeRequests(response=FakeResponse(302, {"status": True}))
        with self.assertRaises(patent_api.ApiError) as ctx:
            call_request(fake)
        self.assertIn("重定向", str(ctx.exception))
        self.assertIs(fake.calls[0]["kwargs"]["allow_redirects"], False)

    def test_401_does_not_echo_key(self):
        fake = FakeRequests(response=FakeResponse(401, {"status": False}))
        with self.assertRaises(patent_api.ApiError) as ctx:
            call_request(fake, key="SECRETKEY")
        message = str(ctx.exception)
        self.assertNotIn("SECRETKEY", message)
        self.assertIn("认证失败", message)

    def test_429_and_5xx_are_retryable(self):
        for status in (429, 500, 503):
            fake = FakeRequests(response=FakeResponse(status, {"status": False}))
            with self.assertRaises(patent_api.RetryableApiError):
                call_request(fake)

    def test_network_exception_is_retryable_and_scrubbed(self):
        fake = FakeRequests(exception=RuntimeError("connect failed for SECRETKEY"))
        with self.assertRaises(patent_api.RetryableApiError) as ctx:
            call_request(fake, key="SECRETKEY")
        self.assertNotIn("SECRETKEY", str(ctx.exception))

    def test_non_json_response(self):
        fake = FakeRequests(response=FakeResponse(200, json_error=True))
        with self.assertRaises(patent_api.ApiError) as ctx:
            call_request(fake)
        self.assertIn("JSON", str(ctx.exception))

    def test_top_level_not_object(self):
        fake = FakeRequests(response=FakeResponse(200, ["not", "dict"]))
        with self.assertRaises(patent_api.ApiError):
            call_request(fake)

    def test_status_false_raises_with_error_code(self):
        payload = {"status": False, "error_code": 4001, "error_msg": "bad query"}
        fake = FakeRequests(response=FakeResponse(200, payload))
        with self.assertRaises(patent_api.ApiError) as ctx:
            call_request(fake)
        self.assertIn("4001", str(ctx.exception))

    def test_search_schema_errors(self):
        for payload in (
            {"status": True, "data": []},
            {"status": True, "data": {}},
            {"status": True, "data": {"results": "nope"}},
        ):
            with mock.patch.object(patent_api, "_request", return_value=payload):
                with self.assertRaises(patent_api.ApiError):
                    patent_api.search_patent("PN:CN114678770A")


# --------------------------------------------------------------------------- #
# 输入校验与路径安全
# --------------------------------------------------------------------------- #

class ValidationTests(unittest.TestCase):
    def test_publication_number_rejects_bad_input(self):
        for bad in ["../etc/passwd", "CN/114", "", "   ", "1234", "C114678770A",
                    "CN114678770A/../x", "CN114678770A" * 5]:
            with self.assertRaises(patent_api.InputError):
                patent_api.validate_publication_number(bad)

    def test_publication_number_accepts_and_uppercases(self):
        self.assertEqual(patent_api.validate_publication_number("cn114678770a"),
                         "CN114678770A")
        self.assertEqual(patent_api.validate_publication_number("JPWO2023017846A1"),
                         "JPWO2023017846A1")

    def test_application_number(self):
        self.assertEqual(patent_api.validate_application_number("202111428627.3"),
                         "202111428627.3")
        for bad in ["", "../2021", "abc", "2021-11428627"]:
            with self.assertRaises(patent_api.InputError):
                patent_api.validate_application_number(bad)

    def test_pn_equivalent_tolerates_padding_only(self):
        self.assertTrue(patent_api.pn_equivalent("US2017018637A1", "US20170018637A1"))
        self.assertFalse(patent_api.pn_equivalent("CN114678770A", "CN114678770B"))
        self.assertFalse(patent_api.pn_equivalent("CN114678770A", "US114678770A"))

    def test_contained_path_blocks_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(patent_api.InputError):
                patent_api.contained_path(tmp, "../evil.md")
            with self.assertRaises(patent_api.InputError):
                patent_api.contained_path(tmp, "/tmp/evil.md")
            inside = patent_api.contained_path(tmp, "ok.md")
            self.assertEqual(inside.parent, Path(tmp).resolve())

    def test_safe_filename_component(self):
        self.assertEqual(patent_api.safe_filename_component("CN114678770A"),
                         "CN114678770A")
        self.assertNotIn("/", patent_api.safe_filename_component("CN/../1"))
        self.assertNotIn("..", patent_api.safe_filename_component("../.."))
        self.assertEqual(patent_api.safe_filename_component(""), "output")


class FamilyParamTests(unittest.TestCase):
    def test_countries_whitelist_and_dedupe(self):
        self.assertEqual(patent_api.parse_countries("jp, JP ,us"), ["JP", "US"])
        self.assertEqual(patent_api.parse_countries(""), ["JP"])
        with self.assertRaises(patent_api.InputError):
            patent_api.parse_countries("XX")
        with self.assertRaises(patent_api.InputError):
            patent_api.parse_countries("JPN")

    def test_max_family_bounds(self):
        self.assertEqual(patent_api.validate_max_family("5"), 5)
        for bad in ("0", "-1", "21", "abc", ""):
            with self.assertRaises(patent_api.InputError):
                patent_api.validate_max_family(bad)


# --------------------------------------------------------------------------- #
# 输出：不覆盖 + 预检
# --------------------------------------------------------------------------- #

class OutputTests(unittest.TestCase):
    def test_conflict_blocks_all_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.md").write_text("old", encoding="utf-8")
            with self.assertRaises(patent_api.OutputConflictError):
                patent_api.write_outputs(tmp, [("b.md", "bee"), ("a.md", "new")])
            self.assertFalse((Path(tmp) / "b.md").exists())
            self.assertEqual((Path(tmp) / "a.md").read_text(encoding="utf-8"), "old")

    def test_identical_content_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.md").write_text("same", encoding="utf-8")
            result = patent_api.write_outputs(tmp, [("a.md", "same")])
            self.assertEqual(result, [("reuse", "a.md")])

    def test_new_file_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = patent_api.write_outputs(tmp, [("a.md", "x")])
            self.assertEqual(result, [("write", "a.md")])
            self.assertEqual((Path(tmp) / "a.md").read_text(encoding="utf-8"), "x")

    def test_write_rejects_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(patent_api.InputError):
                patent_api.write_outputs(tmp, [("../evil.md", "x")])


# --------------------------------------------------------------------------- #
# 检索：多命中 / 远端 pn / 无回退
# --------------------------------------------------------------------------- #

class SearchTests(unittest.TestCase):
    def test_multi_hit_rejected(self):
        payload = {"status": True, "data": {"results": [
            {"pn": "CN114678770A", "patent_id": "p1"},
            {"pn": "CN114678771A", "patent_id": "p2"},
        ]}}
        with mock.patch.object(patent_api, "_request", return_value=payload):
            with self.assertRaises(patent_api.InputError):
                patent_api.resolve_pn("CN114678770A")

    def test_same_unique_id_collapsed(self):
        payload = {"status": True, "data": {"results": [
            {"pn": "CN114678770A", "patent_id": "p1"},
            {"pn": "CN114678770A", "patent_id": "p1"},
        ]}}
        with mock.patch.object(patent_api, "_request", return_value=payload):
            info = patent_api.resolve_pn("CN114678770A")
        self.assertEqual(info["patent_id"], "p1")

    def test_remote_pn_mismatch_rejected(self):
        payload = {"status": True, "data": {"results": [
            {"pn": "CN999999999A", "patent_id": "p1"},
        ]}}
        with mock.patch.object(patent_api, "_request", return_value=payload):
            with self.assertRaises(patent_api.ApiError):
                patent_api.resolve_pn("CN114678770A")

    def test_remote_pn_padding_accepted(self):
        payload = {"status": True, "data": {"results": [
            {"pn": "US20170018637A1", "patent_id": "p1"},
        ]}}
        with mock.patch.object(patent_api, "_request", return_value=payload):
            info = patent_api.resolve_pn("US2017018637A1")
        self.assertEqual(info["pn"], "US20170018637A1")

    def test_missing_patent_id_rejected(self):
        payload = {"status": True, "data": {"results": [{"pn": "CN114678770A"}]}}
        with mock.patch.object(patent_api, "_request", return_value=payload):
            with self.assertRaises(patent_api.ApiError):
                patent_api.resolve_pn("CN114678770A")

    def test_pn_failure_never_falls_back_to_patent_number(self):
        calls = []

        def boom(method, endpoint, params=None, json_body=None, **kwargs):
            calls.append({"endpoint": endpoint, "params": params, "json_body": json_body})
            raise patent_api.ApiError("PN 检索无结果")

        with mock.patch.object(patent_api, "_request", side_effect=boom):
            with self.assertRaises(patent_api.ApiError):
                patent_api.resolve_pn("CN114678770A")
        self.assertTrue(calls)
        # 全调用文本搜 patent_number：检索走 json_body 时旧断言（只查 params）会漏
        for call in calls:
            self.assertNotIn("patent_number", json.dumps(call, ensure_ascii=False))

    def test_apn_multi_hit_rejected(self):
        payload = {"status": True, "data": {"results": [
            {"pn": "CN114678770A", "patent_id": "p1"},
            {"pn": "CN114678770B", "patent_id": "p2"},
        ]}}
        with mock.patch.object(patent_api, "_request", return_value=payload):
            with self.assertRaises(patent_api.InputError):
                patent_api.resolve_apn("202111428627.3")

    def test_fetch_description_requires_patent_id(self):
        with self.assertRaises(patent_api.InputError):
            patent_api.fetch_description("")


# --------------------------------------------------------------------------- #
# fetch_fulltext_md CLI
# --------------------------------------------------------------------------- #

INFO = {"pn": "CN114678770A", "patent_id": "p1", "title": "t"}


class FulltextMainTests(unittest.TestCase):
    def run_main(self, argv, desc="说明书正文 [0001] a", claims="权利要求 [0001] b"):
        with mock.patch.object(fetch_fulltext_md, "resolve_pn", return_value=dict(INFO)), \
             mock.patch.object(fetch_fulltext_md, "resolve_apn", return_value=dict(INFO)), \
             mock.patch.object(fetch_fulltext_md, "fetch_description",
                               return_value=(desc, None)), \
             mock.patch.object(fetch_fulltext_md, "fetch_claims",
                               return_value=(claims, None)):
            return capture(fetch_fulltext_md.main, argv)

    def test_complete_returns_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = self.run_main(["CN114678770A", "--outdir", tmp])
            self.assertEqual(code, 0)
            self.assertTrue((Path(tmp) / "CN114678770A_说明书.md").exists())
            self.assertTrue((Path(tmp) / "CN114678770A_权利要求.md").exists())
            self.assertNotIn("partial", err)

    def test_partial_when_claims_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = self.run_main(["CN114678770A", "--outdir", tmp], claims="")
            self.assertEqual(code, 2)
            self.assertIn("partial", err)
            self.assertTrue((Path(tmp) / "CN114678770A_说明书.md").exists())
            self.assertFalse((Path(tmp) / "CN114678770A_权利要求.md").exists())

    def test_both_empty_returns_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = self.run_main(["CN114678770A", "--outdir", tmp],
                                           desc="", claims="")
            self.assertEqual(code, 1)

    def test_fulltext_never_printed(self):
        marker = "MARKER_UNIQUE_FULLTEXT"
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = self.run_main(
                ["CN114678770A", "--outdir", tmp],
                desc=f"{marker} [0001] x", claims=f"{marker} [0001] y")
            self.assertEqual(code, 0)
            self.assertNotIn(marker, out)
            self.assertNotIn(marker, err)

    def test_invalid_pn_fails_before_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(fetch_fulltext_md, "resolve_pn") as resolver:
                code, out, err = capture(
                    fetch_fulltext_md.main, ["../etc/passwd", "--outdir", tmp])
            self.assertEqual(code, 1)
            resolver.assert_not_called()

    def test_both_pn_and_apn_rejected_before_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(fetch_fulltext_md, "resolve_pn") as r1, \
                 mock.patch.object(fetch_fulltext_md, "resolve_apn") as r2:
                code, out, err = capture(
                    fetch_fulltext_md.main,
                    ["CN114678770A", "--apn", "202111428627.3", "--outdir", tmp])
            self.assertEqual(code, 1)
            r1.assert_not_called()
            r2.assert_not_called()

    def test_missing_ref_rejected_before_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "nope.md")
            with mock.patch.object(fetch_fulltext_md, "resolve_pn") as resolver:
                code, out, err = capture(
                    fetch_fulltext_md.main, ["CN114678770A", "--ref", missing])
            self.assertEqual(code, 1)
            resolver.assert_not_called()

    def test_conflict_prevents_partial_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "CN114678770A_权利要求.md").write_text("old", encoding="utf-8")
            code, out, err = self.run_main(["CN114678770A", "--outdir", tmp])
            self.assertEqual(code, 1)
            self.assertIn("拒绝覆盖", err)
            self.assertFalse((Path(tmp) / "CN114678770A_说明书.md").exists())

    def test_default_outdir_is_workdir_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("fetch_fulltext_md.Path.cwd", return_value=Path(tmp)):
                code, out, err = self.run_main(["CN114678770A"])
            self.assertEqual(code, 0)
            expected = Path(tmp) / "outputs" / "fulltext_CN114678770A"
            self.assertTrue((expected / "CN114678770A_说明书.md").exists())

    def test_ref_does_not_redirect_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            ref = Path(tmp) / "oa.md"
            ref.write_text("x", encoding="utf-8")
            work = Path(tmp) / "work"
            work.mkdir()
            with mock.patch("fetch_fulltext_md.Path.cwd", return_value=work):
                code, out, err = self.run_main(["CN114678770A", "--ref", str(ref)])
            self.assertEqual(code, 0)
            self.assertFalse((ref.parent / "CN114678770A_说明书.md").exists())
            self.assertTrue(
                (work / "outputs" / "fulltext_CN114678770A"
                 / "CN114678770A_说明书.md").exists())


# --------------------------------------------------------------------------- #
# fetch_family_fulltext CLI
# --------------------------------------------------------------------------- #

class FamilyMainTests(unittest.TestCase):
    def test_countries_whitelist_rejected_before_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(fetch_family_fulltext, "resolve_pn") as resolver:
                code, out, err = capture(
                    fetch_family_fulltext.main,
                    ["CN114678770A", "--countries", "XX", "--outdir", tmp])
            self.assertEqual(code, 1)
            resolver.assert_not_called()

    def test_max_family_over_limit_rejected_before_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(fetch_family_fulltext, "resolve_pn") as resolver:
                code, out, err = capture(
                    fetch_family_fulltext.main,
                    ["CN114678770A", "--max-family", "21", "--outdir", tmp])
            self.assertEqual(code, 1)
            resolver.assert_not_called()

    def test_member_fetched_via_patent_id_not_pn(self):
        members = [{"country": "JP", "doc_number": "2023101223", "kind": "A"}]
        seen = []

        def fake_resolve(pn):
            if pn == "CN114678770A":
                return {"pn": "CN114678770A", "patent_id": "p_main", "title": ""}
            return {"pn": "JP2023101223A", "patent_id": "p_jp", "title": ""}

        def fake_desc(pid):
            seen.append(pid)
            return ("JP本文 【0001】 x", "ja")

        def fake_claims(pid):
            seen.append(pid)
            return ("JP权利要求 【0001】 y", "ja")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(fetch_family_fulltext, "resolve_pn",
                                   side_effect=fake_resolve), \
                 mock.patch.object(fetch_family_fulltext, "fetch_description",
                                   side_effect=fake_desc), \
                 mock.patch.object(fetch_family_fulltext, "fetch_claims",
                                   side_effect=fake_claims), \
                 mock.patch.object(fetch_family_fulltext, "fetch_family_members",
                                   return_value=members):
                code, out, err = capture(
                    fetch_family_fulltext.main,
                    ["CN114678770A", "--countries", "JP", "--outdir", tmp])
            self.assertEqual(code, 0)
            self.assertIn("p_jp", seen)
            self.assertNotIn("JP2023101223A", seen)
            report = json.loads(
                (Path(tmp) / "family.json").read_text(encoding="utf-8"))
            self.assertEqual(report["fetched"]["JP2023101223A"]["language"], "ja")
            self.assertEqual(report["fetched"]["JP2023101223A"]["source"],
                             "JP2023101223A")

    def test_language_not_guessed_when_api_silent(self):
        members = [{"country": "JP", "doc_number": "2023101223", "kind": "A"}]

        def fake_resolve(pn):
            pid = "p_main" if pn == "CN114678770A" else "p_jp"
            return {"pn": pn, "patent_id": pid, "title": ""}

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(fetch_family_fulltext, "resolve_pn",
                                   side_effect=fake_resolve), \
                 mock.patch.object(fetch_family_fulltext, "fetch_description",
                                   return_value=("正文", None)), \
                 mock.patch.object(fetch_family_fulltext, "fetch_claims",
                                   return_value=("权项", None)), \
                 mock.patch.object(fetch_family_fulltext, "fetch_family_members",
                                   return_value=members):
                code, out, err = capture(
                    fetch_family_fulltext.main,
                    ["CN114678770A", "--outdir", tmp])
            report = json.loads(
                (Path(tmp) / "family.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertIsNone(report["fetched"]["JP2023101223A"]["language"])
        self.assertEqual(report["fetched"]["JP2023101223A"]["language_source"],
                         "unavailable")

    def test_missing_target_country_is_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(
                    fetch_family_fulltext, "resolve_pn",
                    return_value={"pn": "CN114678770A", "patent_id": "p_main",
                                  "title": ""}), \
                 mock.patch.object(fetch_family_fulltext, "fetch_description",
                                   return_value=("d", None)), \
                 mock.patch.object(fetch_family_fulltext, "fetch_claims",
                                   return_value=("c", None)), \
                 mock.patch.object(fetch_family_fulltext, "fetch_family_members",
                                   return_value=[]):
                code, out, err = capture(
                    fetch_family_fulltext.main,
                    ["CN114678770A", "--countries", "JP", "--outdir", tmp])
            self.assertEqual(code, 2)
            report = json.loads(
                (Path(tmp) / "family.json").read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "partial")
            self.assertEqual(report["members"][0]["reason"], "no_member")

    def test_fallback_counts_against_quota(self):
        members = [
            {"country": "JP", "doc_number": "2023101223", "kind": "A"},
            {"country": "WO", "doc_number": "2023017846", "kind": "A1"},
        ]
        desc_map = {"p_main": "CN本文 [0001] a", "p_jp": "", "p_wo": "WO本文 【0001】 x"}
        claims_map = {"p_main": "CN权项 [0001] b", "p_jp": "", "p_wo": ""}

        def fake_resolve(pn):
            mapping = {"CN114678770A": "p_main", "JP2023101223A": "p_jp",
                       "WO2023017846A1": "p_wo"}
            return {"pn": pn, "patent_id": mapping[pn], "title": ""}

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(fetch_family_fulltext, "resolve_pn",
                                   side_effect=fake_resolve), \
                 mock.patch.object(fetch_family_fulltext, "fetch_description",
                                   side_effect=lambda pid: (desc_map.get(pid, ""), None)), \
                 mock.patch.object(fetch_family_fulltext, "fetch_claims",
                                   side_effect=lambda pid: (claims_map.get(pid, ""), None)), \
                 mock.patch.object(fetch_family_fulltext, "fetch_family_members",
                                   return_value=members):
                code, out, err = capture(
                    fetch_family_fulltext.main,
                    ["CN114678770A", "--countries", "JP", "--max-family", "1",
                     "--outdir", tmp])
            report = json.loads(
                (Path(tmp) / "family.json").read_text(encoding="utf-8"))
            self.assertEqual(report["family_fetch_count"], 1)
            self.assertNotIn("WO2023017846A1", report["fetched"])
            self.assertFalse((Path(tmp) / "WO2023017846A1_说明书.md").exists())
        self.assertEqual(code, 2)

    def test_fulltext_never_printed(self):
        marker = "MARKER_FAMILY_FULLTEXT"
        members = [{"country": "JP", "doc_number": "2023101223", "kind": "A"}]

        def fake_resolve(pn):
            pid = "p_main" if pn == "CN114678770A" else "p_jp"
            return {"pn": pn, "patent_id": pid, "title": ""}

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(fetch_family_fulltext, "resolve_pn",
                                   side_effect=fake_resolve), \
                 mock.patch.object(fetch_family_fulltext, "fetch_description",
                                   return_value=(f"{marker} 正文", None)), \
                 mock.patch.object(fetch_family_fulltext, "fetch_claims",
                                   return_value=(f"{marker} 权项", None)), \
                 mock.patch.object(fetch_family_fulltext, "fetch_family_members",
                                   return_value=members):
                code, out, err = capture(
                    fetch_family_fulltext.main,
                    ["CN114678770A", "--outdir", tmp])
        self.assertEqual(code, 0)
        self.assertNotIn(marker, out)
        self.assertNotIn(marker, err)


# --------------------------------------------------------------------------- #
# extract_numbers
# --------------------------------------------------------------------------- #

class ExtractNumbersTests(unittest.TestCase):
    def test_anchor_hit_but_empty_is_not_verified(self):
        text = "引用下列对比文件\n（此处无号码）\n审查的结论性意见"
        result = extract_numbers.analyze(text)
        self.assertTrue(result["references"]["table_anchor_hit"])
        self.assertTrue(result["references"]["table_anchor_matched_but_empty"])
        self.assertFalse(result["references"]["cross_verified"])

    def test_cross_verified_requires_both_sources(self):
        text = "引用下列对比文件\n| 1 | US2019012345A1 |\n审查的结论性意见"
        result = extract_numbers.analyze(text)
        self.assertEqual(result["references"]["from_table"], ["US2019012345A1"])
        self.assertEqual(result["references"]["from_body"], [])
        self.assertFalse(result["references"]["cross_verified"])

    def test_cross_verified_false_when_both_sources_differ(self):
        """两侧都非空但不一致——此前无此用例，删掉相等判断也全绿。"""
        text = ("引用下列对比文件\n| 1 | US2019012345A1 |\n审查的结论性意见\n"
                "对比文件1（US2019099999A1）公开了…")
        refs = extract_numbers.analyze(text)["references"]
        self.assertEqual(refs["from_table"], ["US2019012345A1"])
        self.assertEqual(refs["from_body"], ["US2019099999A1"])
        self.assertFalse(refs["cross_verified"])
        self.assertEqual(refs["only_in_table"], ["US2019012345A1"])
        self.assertEqual(refs["only_in_body"], ["US2019099999A1"])

    def test_cross_verified_true_when_both_agree(self):
        text = ("引用下列对比文件\n| 1 | US2019012345A1 |\n审查的结论性意见\n"
                "对比文件1（US2019012345A1）公开了…")
        result = extract_numbers.analyze(text)
        self.assertTrue(result["references"]["cross_verified"])

    def test_application_number_three_fields_with_check_digit(self):
        app = extract_numbers.analyze("申请号：202111428627.3")["application_number"]
        self.assertEqual(app["raw"], "202111428627.3")
        self.assertEqual(app["with_check_digit"], "2021114286273")
        self.assertEqual(app["without_check_digit"], "202111428627")
        self.assertEqual(app["normalized"], app["with_check_digit"])
        self.assertEqual(app["check_digit"], "3")
        self.assertTrue(app["check_digit_explicit"])

    def test_application_number_without_dot_never_strips_digit(self):
        app = extract_numbers.analyze("申请号：2021114286273")["application_number"]
        self.assertEqual(app["raw"], "2021114286273")
        self.assertEqual(app["with_check_digit"], "2021114286273")
        self.assertIsNone(app["without_check_digit"])
        self.assertFalse(app["check_digit_explicit"])
        self.assertEqual(app["normalized"], "2021114286273")

    def test_application_number_missing(self):
        app = extract_numbers.analyze("无申请号字段")["application_number"]
        self.assertIsNone(app["raw"])
        self.assertIsNone(app["with_check_digit"])
        self.assertIsNone(app["without_check_digit"])

    def test_main_json_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "oa.md"
            path.write_text(
                "申请号：202111428627.3\n"
                "引用下列对比文件\n| 1 | US2019012345A1 |\n审查的结论性意见",
                encoding="utf-8")
            code, out, err = capture(extract_numbers.main, [str(path), "--json"])
            self.assertEqual(code, 0)
            data = json.loads(out)
            self.assertEqual(data["application_number"]["with_check_digit"],
                             "2021114286273")
            self.assertFalse(data["references"]["cross_verified"])

    def test_missing_input_file_returns_1(self):
        code, out, err = capture(extract_numbers.main, ["/nonexistent/oa.md"])
        self.assertEqual(code, 1)
        self.assertIn("不存在", err)

    # -- 日文书写格式（189734 案实测发现，2026-09-17 补） --------------------- #

    def test_jp_written_new_form_in_body(self):
        text = ("引用下列对比文件\n（空表）\n审查的结论性意见\n"
                "对比文件1（JP 特开 2015-173787A）公开了一种电饭煲。")
        result = extract_numbers.analyze(text)
        self.assertEqual(result["references"]["from_body"], ["JP2015173787A"])
        self.assertIn("JP 特开 2015-173787A -> JP2015173787A",
                      result["references"]["jp_written_normalized"])

    def test_jp_written_heisei_era_conversion(self):
        # JPH 特开平 11-137421A -> 平成11年=1999 -> JP1999137421A
        text = "对比文件2（JPH 特开平 11-137421A）公开了一种电饭煲。"
        result = extract_numbers.analyze(text)
        self.assertEqual(result["references"]["from_body"], ["JP1999137421A"])

    def test_jp_written_showa_era_conversion(self):
        # JPS 特开昭 54-123456A -> 昭和54年=1979 -> JP1979123456A
        text = "对比文件3（JPS 特开昭 54-123456A）公开了一种锁具。"
        result = extract_numbers.analyze(text)
        self.assertEqual(result["references"]["from_body"], ["JP1979123456A"])

    def test_jp_written_fullwidth_hyphen_and_no_space(self):
        text = "对比文件1（JP特开2015－173787A）公开了。"
        result = extract_numbers.analyze(text)
        self.assertEqual(result["references"]["from_body"], ["JP2015173787A"])

    def test_jp_written_missing_kind_defaults_to_A(self):
        text = "对比文件1（JP 特开 2015-173787）公开了。"
        result = extract_numbers.analyze(text)
        self.assertEqual(result["references"]["from_body"], ["JP2015173787A"])

    def test_jp_application_tokugan_not_treated_as_publication(self):
        # 「特愿」是日本申请号，不得当作公开号提取
        text = "对比文件X（JP 特愿 2000-123456）的申请。"
        result = extract_numbers.analyze(text)
        self.assertEqual(result["references"]["from_body"], [])

    def test_jp_written_ambiguous_year_not_converted(self):
        # 新式 JP 但年份非 4 位：不确定，不转换
        text = "对比文件1（JP 特开 15-1234A）公开了。"
        result = extract_numbers.analyze(text)
        self.assertEqual(result["references"]["from_body"], [])

    def test_jp_written_in_table_anchor_region(self):
        text = ("引用下列对比文件\n| 1 | JP 特开 2015-173787A |\n"
                "| 2 | JPH 特开平 11-137421A |\n审查的结论性意见")
        result = extract_numbers.analyze(text)
        self.assertEqual(result["references"]["from_table"],
                         ["JP2015173787A", "JP1999137421A"])

    def test_legacy_jp_hint_for_mismatched_jph(self):
        # JPH 紧凑老编号被数据库错配时给出歧义提示（不自动改写）
        hint = patent_api._legacy_jp_hint("JPH1137421A", "JP1999037421A")
        self.assertIn("平成", hint)
        self.assertIn("JPH1137421A", hint)
        self.assertIn("人工", hint)  # 提示核对而非自动改写

    def test_legacy_jp_hint_empty_for_normal_pn(self):
        self.assertEqual(patent_api._legacy_jp_hint("JP2015173787A", "JP1999037421A"), "")


# --------------------------------------------------------------------------- #
# map_paragraphs
# --------------------------------------------------------------------------- #

class MapParagraphsTests(unittest.TestCase):
    def test_similarity_is_jaccard(self):
        a = {("N", "1")}
        b = {("N", "1"), ("N", "2")}
        self.assertAlmostEqual(map_paragraphs.similarity(a, b), 0.5)
        self.assertEqual(map_paragraphs.similarity(set(), b), 0.0)

    def test_single_shared_anchor_is_not_high(self):
        cn = [("0001", "温度 25 度")]
        jp = [("0001", "温度 25 度")]
        _, _, records, _, _ = map_paragraphs.build_map(cn, jp, [(0, 0)])
        self.assertEqual(records[0]["confidence"], "low")
        self.assertEqual(records[0]["shared_anchor_count"], 1)
        self.assertTrue(records[0]["requires_semantic_review"])

    def test_two_shared_anchors_high_still_requires_review(self):
        cn = [("0001", "温度 25 度，压力 30 kPa，型号 AB")]
        jp = [("0001", "温度 25 度，压力 30 kPa")]
        _, _, records, _, _ = map_paragraphs.build_map(cn, jp, [(0, 0)])
        self.assertEqual(records[0]["confidence"], "high")
        self.assertGreaterEqual(records[0]["shared_anchor_count"], 2)
        self.assertTrue(records[0]["requires_semantic_review"])

    def test_two_shared_anchors_but_low_jaccard_is_low(self):
        """锚点数量达标但 Jaccard 不足——此前只验锚点数，退化也全绿。"""
        cn = [("0001", "温度 25 度，压力 30 kPa，型号 AB，编号 CD，规格 EF")]
        jp = [("0001", "温度 25 度，圧力 30 kPa，型番 GH，番号 IJ，仕様 KL")]
        _, _, records, _, _ = map_paragraphs.build_map(cn, jp, [(0, 0)])
        rec = records[0]
        self.assertEqual(rec["shared_anchor_count"], 2)
        self.assertLess(rec["anchor_similarity"], map_paragraphs.JACCARD_HIGH)
        self.assertEqual(rec["confidence"], "low")

    def test_all_records_require_semantic_review(self):
        cn = [("0001", "温度 25 度"), ("0002", "压力 30 kPa")]
        jp = [("0001", "温度 25 度"), ("0002", "压力 30 kPa")]
        _, _, records, _, _ = map_paragraphs.build_map(cn, jp, [(0, 0), (1, 1)])
        self.assertTrue(records)
        for record in records:
            self.assertTrue(record["requires_semantic_review"])

    def test_cross_reference_not_treated_as_paragraph(self):
        text = "[0001] 第一段，参见[0002]所述内容。\n[0002] 第二段。"
        paras = map_paragraphs.parse_paragraphs(text, map_paragraphs.CN_PARA_RE)
        self.assertEqual([num for num, _ in paras], ["0001", "0002"])
        self.assertIn("参见[0002]", paras[0][1])

    def test_inline_paragraph_number_ignored(self):
        text = "前言 [0001] 这是行内，不应算段落号。\n[0002] 正常段落。"
        paras = map_paragraphs.parse_paragraphs(text, map_paragraphs.CN_PARA_RE)
        self.assertEqual([num for num, _ in paras], ["0002"])

    def test_markdown_lists_unmapped_paragraphs(self):
        md = map_paragraphs.to_markdown([], 3, 2, ["0002", "0003"], ["0001"])
        self.assertIn("未映射段落", md)
        self.assertIn("[0002]", md)
        self.assertIn("【0001】", md)

    def test_docstring_does_not_advertise_json_flag(self):
        self.assertNotIn("--json", map_paragraphs.__doc__ or "")

    def test_main_writes_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            cn = Path(tmp) / "cn.md"
            jp = Path(tmp) / "jp.md"
            cn.write_text("[0001] 温度 25 度，压力 30 kPa\n[0002] 结束。", encoding="utf-8")
            jp.write_text("【0001】 温度 25 度，压力 30 kPa\n【0002】 終わり。",
                          encoding="utf-8")
            code, out, err = capture(
                map_paragraphs.main, [str(cn), str(jp), "--outdir", tmp])
            self.assertEqual(code, 0)
            data = json.loads(
                (Path(tmp) / "paragraph_map.json").read_text(encoding="utf-8"))
            self.assertTrue(data["requires_semantic_review"])
            self.assertTrue(data["records"][0]["requires_semantic_review"])
            md = (Path(tmp) / "paragraph_map.md").read_text(encoding="utf-8")
            self.assertIn("未映射段落", md)
            self.assertIn("候选", md)

    def test_main_missing_input_returns_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            jp = Path(tmp) / "jp.md"
            jp.write_text("【0001】 x", encoding="utf-8")
            code, out, err = capture(
                map_paragraphs.main, [str(Path(tmp) / "nope.md"), str(jp)])
            self.assertEqual(code, 1)

    def test_main_unparsable_returns_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            cn = Path(tmp) / "cn.md"
            jp = Path(tmp) / "jp.md"
            cn.write_text("没有段落号", encoding="utf-8")
            jp.write_text("也没有", encoding="utf-8")
            code, out, err = capture(
                map_paragraphs.main, [str(cn), str(jp), "--outdir", tmp])
            self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
