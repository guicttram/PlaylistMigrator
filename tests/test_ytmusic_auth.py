import json

import pytest
from typer.testing import CliRunner

from cli_migrator.cli import app
from cli_migrator.providers.ytmusic import YTAuthError, YTMusicClient
from cli_migrator.providers.ytmusic_auth import build_headers, write_auth_file

RAW = """POST /youtubei/v1/browse?prettyPrint=false HTTP/3\r
Host: music.youtube.com\r
User-Agent: Mozilla/5.0\r
Accept-Encoding: gzip, deflate, br\r
Content-Type: application/json\r
Content-Encoding: gzip\r
Connection: keep-alive\r
Alt-Used: music.youtube.com\r
Priority: u=4\r
Sec-Fetch-Mode: same-origin\r
Authorization: SAPISIDHASH abc\r
Cookie: __Secure-3PAPISID=secret\r
X-Goog-AuthUser: 0\r
"""


def test_only_the_session_headers_survive():
    headers = build_headers(RAW)
    assert headers["cookie"] == "__Secure-3PAPISID=secret" and headers["x-goog-authuser"] == "0"
    assert not {"host", "accept-encoding", "content-type", "content-encoding", "connection",
                "alt-used", "priority", "sec-fetch-mode"} & set(headers)


def test_file_is_replaced_only_when_the_login_works(tmp_path):
    path = tmp_path / "browser.json"
    path.write_text("old")

    def refuse(_):
        raise RuntimeError("not logged in")

    with pytest.raises(RuntimeError):
        write_auth_file(RAW, path, check=refuse)
    assert path.read_text() == "old" and list(tmp_path.iterdir()) == [path]
    assert write_auth_file(RAW, path, check=lambda _: "Me") == "Me"
    assert "cookie" in json.loads(path.read_text()) and list(tmp_path.iterdir()) == [path]


def test_incomplete_paste_fails_without_echoing_it(tmp_path):
    result = CliRunner().invoke(app, ["browser-auth-setup"], input="Cookie: topsecret\n",
                                env={"YTMUSIC_AUTH_FILE": str(tmp_path / "b.json")})
    assert result.exit_code == 1 and "topsecret" not in result.output
    assert not (tmp_path / "b.json").exists()


def test_refused_session_points_to_the_command(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)

    def refused():
        raise RuntimeError("Server returned HTTP 401: Unauthorized.")

    with pytest.raises(YTAuthError, match="browser-auth-setup"):
        YTMusicClient._retry(refused)
