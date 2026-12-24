from __future__ import annotations

import asyncio
import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from openpyxl import load_workbook

from desktop_app.browser_utils import detect_available_browsers
from desktop_app.config import AppSettings, ConfigStore
from desktop_app.exporter import export_result_to_excel
from desktop_app.server import create_app
from desktop_app.service import (
    TikTokService,
    normalize_hashtag,
    normalize_playlist_id,
    normalize_sound_id,
    normalize_username,
    parse_video_input,
)


# -------------------- 1. 输入标准化单元测试 --------------------


def test_normalize_username():
    assert normalize_username("therock") == "therock"
    assert normalize_username("@therock") == "therock"
    assert normalize_username("https://www.tiktok.com/@therock?lang=en") == "therock"
    assert normalize_username("https://www.tiktok.com/@user.name/video/123456") == "user.name"
    with pytest.raises(ValueError):
        normalize_username("   ")


def test_normalize_hashtag():
    assert normalize_hashtag("funny") == "funny"
    assert normalize_hashtag("#funny") == "funny"
    assert normalize_hashtag("https://www.tiktok.com/tag/funny?lang=zh") == "funny"
    with pytest.raises(ValueError):
        normalize_hashtag("")


def test_normalize_sound_id():
    assert normalize_sound_id("7016547803243022337") == "7016547803243022337"
    assert (
        normalize_sound_id("https://www.tiktok.com/music/original-sound-7016547803243022337")
        == "7016547803243022337"
    )
    with pytest.raises(ValueError):
        normalize_sound_id("invalid-sound")


def test_normalize_playlist_id():
    assert normalize_playlist_id("7426714779919797038") == "7426714779919797038"
    assert (
        normalize_playlist_id("https://www.tiktok.com/@user/playlist/My-List-7426714779919797038")
        == "7426714779919797038"
    )
    with pytest.raises(ValueError):
        normalize_playlist_id("no-id-here")


def test_parse_video_input():
    vid, url = parse_video_input("7106686413101468970")
    assert vid == "7106686413101468970"
    assert url == "https://www.tiktok.com/@tiktok/video/7106686413101468970"

    vid, url = parse_video_input(
        "https://www.tiktok.com/@davidteathercodes/video/7106686413101468970?is_from_webapp=1"
    )
    assert vid == "7106686413101468970"
    assert url == "https://www.tiktok.com/@davidteathercodes/video/7106686413101468970"

    vid, url = parse_video_input("https://www.tiktok.com/@user/photo/7300000000000000001")
    assert vid == "7300000000000000001"
    assert "/photo/7300000000000000001" in url

    vid, url = parse_video_input("https://vm.tiktok.com/ZM123456/")
    assert vid is None
    assert url == "https://vm.tiktok.com/ZM123456/"


# -------------------- 2. 配置与代理格式转换 --------------------


def test_config_store_and_proxy_formats(tmp_path: Path):
    cfg_path = tmp_path / "settings.json"
    store = ConfigStore(settings_path=cfg_path)
    assert store.to_playwright_proxy() is None
    assert store.to_requests_proxy() is None
    assert store.to_httpx_proxy() is None

    saved = store.save(
        AppSettings(
            ms_token="abc123",
            proxy_enabled=True,
            proxy_url="http://127.0.0.1:7890",
            proxy_username="alice",
            proxy_password="secret",
            download_dir=str(tmp_path / "dl"),
        )
    )
    assert saved.ms_token == "abc123"
    assert cfg_path.exists()

    reloaded = ConfigStore(settings_path=cfg_path)
    assert reloaded.settings.ms_token == "abc123"
    assert reloaded.to_playwright_proxy() == {
        "server": "http://127.0.0.1:7890",
        "username": "alice",
        "password": "secret",
    }
    assert reloaded.to_requests_proxy() == {
        "http": "http://alice:secret@127.0.0.1:7890",
        "https": "http://alice:secret@127.0.0.1:7890",
    }
    assert reloaded.to_httpx_proxy() == "http://alice:secret@127.0.0.1:7890"


def test_detect_available_browsers(tmp_path: Path):
    fake_bin = tmp_path / "my-chrome"
    fake_bin.write_text("#!/bin/sh\n")
    info = detect_available_browsers(str(fake_bin))
    assert info["ready"] is True
    assert info["recommended_path"] == str(fake_bin)
    assert info["recommended_source"] == "custom"


# -------------------- 3. Excel 导出验证 --------------------


def test_export_excel_videos_and_info():
    video_entry = {
        "module": "trending",
        "data_type": "videos",
        "title": "热门趋势视频",
        "rows": [
            {
                "id": "111",
                "author_username": "demo",
                "author_nickname": "Demo User",
                "desc": "测试视频文案",
                "create_time": "2026-12-24 10:00:00",
                "play_count": 12345,
                "digg_count": 678,
                "comment_count": 12,
                "share_count": 3,
                "collect_count": 45,
                "duration": 15,
                "music_title": "Test Song",
                "hashtags": "#funny",
                "url": "https://www.tiktok.com/@demo/video/111",
                "cover_url": "https://example.com/c.jpg",
            }
        ],
    }
    xlsx_bytes, filename = export_result_to_excel(video_entry)
    assert filename.endswith(".xlsx")
    wb = load_workbook(io.BytesIO(xlsx_bytes))
    ws = wb.active
    assert ws.cell(row=1, column=1).value == "视频 ID"
    assert ws.cell(row=2, column=1).value == "111"
    assert ws.cell(row=2, column=6).value == 12345
    assert ws.freeze_panes == "A2"

    info_entry = {
        "module": "user",
        "data_type": "info",
        "title": "用户资料_@demo",
        "created_at": "2026-12-24 10:00:00",
        "info": {"username": "demo", "follower_count": 999},
        "info_labels": {"username": "用户名", "follower_count": "粉丝数"},
    }
    info_bytes, _ = export_result_to_excel(info_entry)
    wb2 = load_workbook(io.BytesIO(info_bytes))
    assert "汇总信息" in wb2.sheetnames
    assert wb2.active.cell(row=2, column=1).value == "用户名"
    assert wb2.active.cell(row=2, column=2).value == "demo"


# -------------------- 4. 全部 8 大模块 API + 下载 + 导出集成测试 --------------------


def _sample_video_dict(vid: str = "7106686413101468970") -> dict:
    return {
        "id": vid,
        "desc": "sample video",
        "createTime": 1700000000,
        "author": {"uniqueId": "alice", "nickname": "Alice"},
        "stats": {"playCount": 1000, "diggCount": 50, "commentCount": 5, "shareCount": 2, "collectCount": 1},
        "video": {"duration": 12, "playAddr": "https://cdn.example.com/v.mp4", "cover": "https://cdn.example.com/c.jpg"},
        "music": {"id": "7016547803243022337", "title": "Cool Sound"},
        "challenges": [{"title": "funny"}],
    }


async def _async_gen(items):
    for item in items:
        yield item


def _make_fake_api():
    fake_api = MagicMock()
    session = SimpleNamespace(headers={"user-agent": "UA"}, proxy=None, ms_token="tok", is_valid=True)
    fake_api.sessions = [session]
    fake_api.health_check = AsyncMock(return_value={"healthy_sessions": 1})
    fake_api.close_sessions = AsyncMock()
    fake_api._get_valid_session_index = AsyncMock(return_value=(0, session))
    fake_api.get_session_cookies = AsyncMock(return_value={"msToken": "tok"})

    # 1. Trending
    fake_api.trending.videos = lambda count=20: _async_gen(
        [SimpleNamespace(as_dict=_sample_video_dict("1001"))]
    )

    # 2. Video
    def fake_video(id=None, url=None):
        v = MagicMock()
        v.id = id
        v.url = url
        v.info = AsyncMock(return_value=_sample_video_dict(id or "1002"))
        v.comments = lambda count=30, cursor=0: _async_gen(
            [
                SimpleNamespace(
                    as_dict={
                        "cid": "c1",
                        "text": "nice video!",
                        "digg_count": 10,
                        "reply_comment_total": 1,
                        "create_time": 1700000100,
                        "user": {"unique_id": "bob", "nickname": "Bob"},
                    }
                )
            ]
        )
        return v

    fake_api.video = fake_video

    # 3. User
    def fake_user(username=None):
        u = MagicMock()
        u.info = AsyncMock(
            return_value={
                "userInfo": {
                    "user": {"id": "u1", "uniqueId": username, "nickname": "Alice", "secUid": "sec1", "verified": True},
                    "stats": {"followerCount": 500, "followingCount": 10, "heartCount": 2000, "videoCount": 8},
                }
            }
        )
        u.videos = lambda count=20, cursor=0: _async_gen([SimpleNamespace(as_dict=_sample_video_dict("2001"))])
        u.liked = lambda count=20, cursor=0: _async_gen([SimpleNamespace(as_dict=_sample_video_dict("2002"))])
        u.playlists = lambda count=20, cursor=0: _async_gen(
            [
                SimpleNamespace(
                    as_dict={
                        "id": "7426714779919797038",
                        "name": "Favorites",
                        "videoCount": 3,
                        "creator": {"uniqueId": username},
                        "cover": "https://cdn.example.com/p.jpg",
                    }
                )
            ]
        )
        return u

    fake_api.user = fake_user

    # 5. Hashtag
    def fake_hashtag(name=None):
        h = MagicMock()
        h.info = AsyncMock(
            return_value={
                "challengeInfo": {
                    "challenge": {"id": "h1", "title": name, "desc": "desc"},
                    "stats": {"videoCount": 120, "viewCount": 99999},
                }
            }
        )
        h.videos = lambda count=20, cursor=0: _async_gen([SimpleNamespace(as_dict=_sample_video_dict("3001"))])
        return h

    fake_api.hashtag = fake_hashtag

    # 6. Sound
    def fake_sound(id=None):
        s = MagicMock()
        s.info = AsyncMock(
            return_value={
                "musicInfo": {
                    "music": {"id": id, "title": "Hit Song", "duration": 30, "original": True},
                    "author": {"uniqueId": "singer"},
                    "stats": {"videoCount": 55},
                }
            }
        )
        s.videos = lambda count=20, cursor=0: _async_gen([SimpleNamespace(as_dict=_sample_video_dict("4001"))])
        return s

    fake_api.sound = fake_sound

    # 7. Playlist
    def fake_playlist(id=None):
        p = MagicMock()
        p.info = AsyncMock(
            return_value={
                "mixInfo": {
                    "id": id,
                    "name": "Best Hits",
                    "videoCount": 5,
                    "creator": {"uniqueId": "alice"},
                }
            }
        )
        p.videos = lambda count=20, cursor=0: _async_gen([SimpleNamespace(as_dict=_sample_video_dict("5001"))])
        return p

    fake_api.playlist = fake_playlist

    # 8. Search
    fake_api.search.users = lambda kw, count=20, cursor=0: _async_gen(
        [SimpleNamespace(user_id="su1", username="found_user", sec_uid="sec_su1")]
    )

    # make_request used by related_videos, comment replies, search videos
    async def fake_make_request(url, params=None, **kwargs):
        if "related/item_list" in url:
            return {"itemList": [_sample_video_dict("6001")], "hasMore": False}
        if "comment/list/reply" in url:
            assert params["item_id"] == "7106686413101468970"
            return {
                "comments": [
                    {
                        "cid": "r1",
                        "text": "reply text",
                        "digg_count": 2,
                        "reply_comment_total": 0,
                        "create_time": 1700000200,
                        "user": {"unique_id": "carol", "nickname": "Carol"},
                    }
                ],
                "has_more": False,
                "cursor": 20,
            }
        if "search/item/full" in url:
            return {"item_list": [_sample_video_dict("7001")], "has_more": False, "cursor": 10}
        return {}

    fake_api.make_request = AsyncMock(side_effect=fake_make_request)
    return fake_api


def test_all_8_modules_export_and_download(tmp_path: Path):
    async def run():
        store = ConfigStore(settings_path=tmp_path / "settings.json")
        store.update(download_dir=str(tmp_path / "downloads"))
        svc = TikTokService(store)
        fake_api = _make_fake_api()
        svc._api = fake_api
        svc._session_connected = True

        app = create_app(config_store=store, service=svc)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # health & settings
            r = await client.get("/api/health")
            assert r.status_code == 200 and r.json()["ok"] is True

            r = await client.get("/api/settings")
            assert r.status_code == 200

            # 1. Trending
            r = await client.post("/api/modules/trending", json={"count": 5})
            assert r.status_code == 200
            trending_id = r.json()["result_id"]
            assert r.json()["rows"][0]["id"] == "1001"

            # 2. Video info & related
            r = await client.post("/api/modules/video/info", json={"inputs": ["7106686413101468970"]})
            assert r.status_code == 200 and r.json()["rows"][0]["id"] == "7106686413101468970"

            r = await client.post("/api/modules/video/related", json={"video": "7106686413101468970", "count": 5})
            assert r.status_code == 200 and r.json()["rows"][0]["id"] == "6001"

            # 3. User (info / videos / liked / playlists)
            for action in ("info", "videos", "liked", "playlists"):
                r = await client.post("/api/modules/user", json={"username": "@alice", "action": action, "count": 5})
                assert r.status_code == 200, (action, r.text)

            # 4. Comment list & replies
            r = await client.post("/api/modules/comment/list", json={"video": "7106686413101468970", "count": 5})
            assert r.status_code == 200 and r.json()["rows"][0]["comment_id"] == "c1"

            r = await client.post(
                "/api/modules/comment/replies",
                json={"video_id": "7106686413101468970", "comment_id": "c1", "count": 5},
            )
            assert r.status_code == 200 and r.json()["rows"][0]["comment_id"] == "r1"

            # 5. Hashtag
            r = await client.post("/api/modules/hashtag", json={"name": "#funny", "action": "info"})
            assert r.status_code == 200 and r.json()["info"]["name"] == "funny"
            r = await client.post("/api/modules/hashtag", json={"name": "#funny", "action": "videos", "count": 5})
            assert r.status_code == 200 and r.json()["rows"][0]["id"] == "3001"

            # 6. Sound
            r = await client.post("/api/modules/sound", json={"sound": "7016547803243022337", "action": "info"})
            assert r.status_code == 200 and r.json()["info"]["title"] == "Hit Song"
            r = await client.post("/api/modules/sound", json={"sound": "7016547803243022337", "action": "videos", "count": 5})
            assert r.status_code == 200 and r.json()["rows"][0]["id"] == "4001"

            # 7. Playlist
            r = await client.post("/api/modules/playlist", json={"playlist": "7426714779919797038", "action": "info"})
            assert r.status_code == 200 and r.json()["info"]["name"] == "Best Hits"
            r = await client.post("/api/modules/playlist", json={"playlist": "7426714779919797038", "action": "videos", "count": 5})
            assert r.status_code == 200 and r.json()["rows"][0]["id"] == "5001"

            # 8. Search users & videos
            r = await client.post("/api/modules/search", json={"keyword": "cats", "target": "users", "count": 5})
            assert r.status_code == 200 and r.json()["rows"][0]["username"] == "found_user"
            r = await client.post("/api/modules/search", json={"keyword": "cats", "target": "videos", "count": 5})
            assert r.status_code == 200 and r.json()["rows"][0]["id"] == "7001"

            # Excel export (stream + save to disk)
            r = await client.post("/api/export/excel", json={"result_id": trending_id, "save_to_disk": False})
            assert r.status_code == 200
            wb = load_workbook(io.BytesIO(r.content))
            assert wb.active.cell(row=2, column=1).value == "1001"

            r = await client.post("/api/export/excel", json={"result_id": trending_id, "save_to_disk": True})
            assert r.status_code == 200 and Path(r.json()["path"]).exists()

            # Batch MP4 download (mock httpx stream)
            class FakeStreamResponse:
                status_code = 200

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return False

                async def aiter_bytes(self):
                    yield b"\x00\x00\x00\x18ftypmp42"
                    yield b"fake-mp4-data"

            class FakeAsyncClient:
                def __init__(self, *args, **kwargs):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return False

                def stream(self, *args, **kwargs):
                    return FakeStreamResponse()

            with patch("desktop_app.service.httpx.AsyncClient", FakeAsyncClient):
                r = await client.post("/api/download/videos", json={"result_id": trending_id})
                assert r.status_code == 200
                task_id = r.json()["task_id"]

                for _ in range(30):
                    await asyncio.sleep(0.05)
                    t = await client.get(f"/api/tasks/{task_id}")
                    if t.json()["status"] != "running":
                        break
                task_data = t.json()
                assert task_data["status"] == "completed"
                assert task_data["succeeded"] == 1
                saved_file = Path(task_data["files"][0])
                assert saved_file.exists() and saved_file.stat().st_size > 0

    asyncio.run(run())
