from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


# -------------------- 请求模型 --------------------


class TrendingRequest(BaseModel):
    count: int = Field(default=20, ge=1, le=200)


class VideoInfoRequest(BaseModel):
    inputs: list[str] = Field(min_length=1, max_length=50)


class VideoRelatedRequest(BaseModel):
    video: str = Field(min_length=1)
    count: int = Field(default=20, ge=1, le=100)


class UserRequest(BaseModel):
    username: str = Field(min_length=1)
    action: Literal["info", "videos", "liked", "playlists"] = "info"
    count: int = Field(default=20, ge=1, le=200)
    cursor: int = Field(default=0, ge=0)


class CommentListRequest(BaseModel):
    video: str = Field(min_length=1)
    count: int = Field(default=30, ge=1, le=200)
    cursor: int = Field(default=0, ge=0)


class CommentRepliesRequest(BaseModel):
    video_id: str = Field(min_length=1)
    comment_id: str = Field(min_length=1)
    count: int = Field(default=20, ge=1, le=200)
    cursor: int = Field(default=0, ge=0)


class HashtagRequest(BaseModel):
    name: str = Field(min_length=1)
    action: Literal["info", "videos"] = "videos"
    count: int = Field(default=20, ge=1, le=200)
    cursor: int = Field(default=0, ge=0)


class SoundRequest(BaseModel):
    sound: str = Field(min_length=1)
    action: Literal["info", "videos"] = "videos"
    count: int = Field(default=20, ge=1, le=200)
    cursor: int = Field(default=0, ge=0)


class PlaylistRequest(BaseModel):
    playlist: str = Field(min_length=1)
    action: Literal["info", "videos"] = "videos"
    count: int = Field(default=20, ge=1, le=200)
    cursor: int = Field(default=0, ge=0)


class SearchRequest(BaseModel):
    keyword: str = Field(min_length=1)
    target: Literal["users", "videos"] = "users"
    count: int = Field(default=20, ge=1, le=100)
    cursor: int = Field(default=0, ge=0)


class ExportExcelRequest(BaseModel):
    result_id: str = Field(min_length=1)
    selected_indices: Optional[list[int]] = None
    save_to_disk: bool = False


class BatchDownloadRequest(BaseModel):
    result_id: str = Field(min_length=1)
    selected_indices: Optional[list[int]] = None


class OpenFolderRequest(BaseModel):
    path: Optional[str] = None


# -------------------- 数据标准化辅助 --------------------


def _safe_int(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _format_timestamp(ts: Any) -> str:
    if ts is None or ts == "":
        return ""
    try:
        num = int(ts)
        if num <= 0:
            return ""
        return datetime.fromtimestamp(num).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return str(ts)


def _extract_url_field(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        url_list = value.get("urlList") or value.get("url_list") or []
        if isinstance(url_list, list) and url_list:
            return str(url_list[0])
    return ""


def normalize_video_row(data: dict) -> dict:
    """将 TikTok 视频原始 JSON 字典转换为前端表格和 Excel 通用的标准行。"""
    vid = str(data.get("id") or data.get("aweme_id") or "")
    author = data.get("author")
    if isinstance(author, dict):
        author_username = str(author.get("uniqueId") or author.get("unique_id") or "")
        author_nickname = str(author.get("nickname") or author_username)
    elif isinstance(author, str):
        author_username = author
        author_nickname = author
    else:
        author_username = ""
        author_nickname = ""

    stats = data.get("statsV2") or data.get("stats") or {}
    video_obj = data.get("video") or {}
    music_obj = data.get("music") or {}

    challenges = data.get("challenges") or []
    hashtag_names: list[str] = []
    for ch in challenges:
        if isinstance(ch, dict):
            title = ch.get("title") or ch.get("name")
            if title:
                hashtag_names.append(f"#{title}")

    play_addr = _extract_url_field(video_obj.get("playAddr") or video_obj.get("play_addr"))
    download_addr = _extract_url_field(
        video_obj.get("downloadAddr") or video_obj.get("download_addr")
    )
    cover_url = _extract_url_field(
        video_obj.get("cover") or video_obj.get("originCover") or video_obj.get("dynamicCover")
    )

    video_url = ""
    if vid:
        handle = author_username or "tiktok"
        video_url = f"https://www.tiktok.com/@{handle}/video/{vid}"

    return {
        "id": vid,
        "desc": str(data.get("desc") or ""),
        "author_username": author_username,
        "author_nickname": author_nickname,
        "create_time": _format_timestamp(data.get("createTime") or data.get("create_time")),
        "play_count": _safe_int(stats.get("playCount") or stats.get("play_count")),
        "digg_count": _safe_int(stats.get("diggCount") or stats.get("digg_count")),
        "comment_count": _safe_int(stats.get("commentCount") or stats.get("comment_count")),
        "share_count": _safe_int(stats.get("shareCount") or stats.get("share_count")),
        "collect_count": _safe_int(stats.get("collectCount") or stats.get("collect_count")),
        "duration": _safe_int(video_obj.get("duration")),
        "music_title": str(music_obj.get("title") or ""),
        "music_id": str(music_obj.get("id") or ""),
        "hashtags": " ".join(hashtag_names),
        "url": video_url,
        "cover_url": cover_url,
        "download_addr": download_addr,
        "play_addr": play_addr,
    }


def normalize_user_row(data: dict) -> dict:
    """支持 userInfo/user/stats 包裹结构以及 search 返回的 user_info 结构。"""
    if "userInfo" in data and isinstance(data["userInfo"], dict):
        user_obj = data["userInfo"].get("user") or {}
        stats_obj = data["userInfo"].get("stats") or data["userInfo"].get("statsV2") or {}
    elif "user_info" in data and isinstance(data["user_info"], dict):
        user_obj = data["user_info"]
        stats_obj = data["user_info"]
    else:
        user_obj = data
        stats_obj = data.get("stats") or data

    username = str(user_obj.get("uniqueId") or user_obj.get("unique_id") or "")
    avatar = (
        user_obj.get("avatarLarger")
        or user_obj.get("avatarMedium")
        or user_obj.get("avatarThumb")
        or _extract_url_field(user_obj.get("avatar_thumb"))
        or ""
    )

    return {
        "user_id": str(user_obj.get("id") or user_obj.get("uid") or user_obj.get("user_id") or ""),
        "username": username,
        "nickname": str(user_obj.get("nickname") or username),
        "sec_uid": str(user_obj.get("secUid") or user_obj.get("sec_uid") or ""),
        "signature": str(user_obj.get("signature") or ""),
        "verified": bool(user_obj.get("verified") or user_obj.get("custom_verify")),
        "follower_count": _safe_int(
            stats_obj.get("followerCount") or stats_obj.get("follower_count")
        ),
        "following_count": _safe_int(
            stats_obj.get("followingCount") or stats_obj.get("following_count")
        ),
        "heart_count": _safe_int(
            stats_obj.get("heartCount")
            or stats_obj.get("heart")
            or stats_obj.get("total_favorited")
        ),
        "video_count": _safe_int(
            stats_obj.get("videoCount") or stats_obj.get("aweme_count")
        ),
        "avatar_url": str(avatar),
        "profile_url": f"https://www.tiktok.com/@{username}" if username else "",
    }


def normalize_comment_row(data: dict, video_id: str = "") -> dict:
    usr = data.get("user") or {}
    username = str(usr.get("unique_id") or usr.get("uniqueId") or "")
    nickname = str(usr.get("nickname") or username)
    return {
        "comment_id": str(data.get("cid") or data.get("id") or ""),
        "video_id": str(video_id or data.get("aweme_id") or ""),
        "author_username": username,
        "author_nickname": nickname,
        "text": str(data.get("text") or ""),
        "likes_count": _safe_int(data.get("digg_count") or data.get("diggCount")),
        "reply_count": _safe_int(
            data.get("reply_comment_total") or data.get("reply_count")
        ),
        "create_time": _format_timestamp(data.get("create_time") or data.get("createTime")),
    }


def normalize_playlist_row(data: dict) -> dict:
    mix = data.get("mixInfo") if isinstance(data.get("mixInfo"), dict) else data
    creator = mix.get("creator") or {}
    if isinstance(creator, dict):
        creator_username = str(creator.get("uniqueId") or creator.get("unique_id") or "")
    else:
        creator_username = str(creator)
    playlist_id = str(mix.get("id") or mix.get("mixId") or "")
    return {
        "playlist_id": playlist_id,
        "name": str(mix.get("name") or mix.get("mixName") or ""),
        "video_count": _safe_int(mix.get("videoCount")),
        "creator_username": creator_username,
        "cover_url": str(mix.get("cover") or ""),
        "url": (
            f"https://www.tiktok.com/@{creator_username}/playlist/{playlist_id}"
            if creator_username and playlist_id
            else ""
        ),
    }


def normalize_hashtag_info(data: dict) -> dict:
    ch_info = data.get("challengeInfo") or {}
    ch = ch_info.get("challenge") or data
    stats = ch_info.get("stats") or ch_info.get("statsV2") or data.get("stats") or {}
    name = str(ch.get("title") or ch.get("name") or "")
    return {
        "id": str(ch.get("id") or ""),
        "name": name,
        "desc": str(ch.get("desc") or ""),
        "video_count": _safe_int(stats.get("videoCount") or stats.get("video_count")),
        "view_count": _safe_int(stats.get("viewCount") or stats.get("view_count")),
        "is_commerce": bool(ch.get("isCommerce")),
        "url": f"https://www.tiktok.com/tag/{name}" if name else "",
        "cover_url": str(ch.get("coverLarger") or ch.get("coverMedium") or ""),
    }


def normalize_sound_info(data: dict) -> dict:
    music_info = data.get("musicInfo") or {}
    music = music_info.get("music") or data.get("music") or data
    author = music_info.get("author") or {}
    if isinstance(author, dict):
        author_name = str(author.get("uniqueId") or author.get("nickname") or "")
    else:
        author_name = str(author or music.get("authorName") or "")
    stats = music_info.get("stats") or data.get("stats") or {}
    sound_id = str(music.get("id") or "")
    return {
        "id": sound_id,
        "title": str(music.get("title") or ""),
        "author": author_name,
        "duration": _safe_int(music.get("duration")),
        "original": bool(music.get("original")),
        "video_count": _safe_int(stats.get("videoCount") or stats.get("video_count")),
        "play_url": str(music.get("playUrl") or ""),
        "cover_url": str(music.get("coverLarge") or music.get("coverMedium") or ""),
        "url": f"https://www.tiktok.com/music/sound-{sound_id}" if sound_id else "",
    }
