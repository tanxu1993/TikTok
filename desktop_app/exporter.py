from __future__ import annotations

import io
import re
from datetime import datetime
from typing import Any, Optional

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


COLUMN_SCHEMAS: dict[str, list[tuple[str, str]]] = {
    "videos": [
        ("id", "视频 ID"),
        ("author_username", "作者用户名"),
        ("author_nickname", "作者昵称"),
        ("desc", "视频文案"),
        ("create_time", "发布时间"),
        ("play_count", "播放量"),
        ("digg_count", "点赞数"),
        ("comment_count", "评论数"),
        ("share_count", "分享数"),
        ("collect_count", "收藏数"),
        ("duration", "时长(秒)"),
        ("music_title", "背景音乐"),
        ("hashtags", "话题标签"),
        ("url", "视频链接"),
        ("cover_url", "封面链接"),
    ],
    "users": [
        ("user_id", "用户 ID"),
        ("username", "用户名"),
        ("nickname", "昵称"),
        ("verified", "蓝V认证"),
        ("follower_count", "粉丝数"),
        ("following_count", "关注数"),
        ("heart_count", "获赞总数"),
        ("video_count", "视频数"),
        ("signature", "个人简介"),
        ("sec_uid", "secUid"),
        ("profile_url", "主页链接"),
    ],
    "comments": [
        ("comment_id", "评论 ID"),
        ("video_id", "视频 ID"),
        ("author_username", "评论者用户名"),
        ("author_nickname", "评论者昵称"),
        ("text", "评论内容"),
        ("likes_count", "点赞数"),
        ("reply_count", "回复数"),
        ("create_time", "评论时间"),
    ],
    "playlists": [
        ("playlist_id", "合集 ID"),
        ("name", "合集名称"),
        ("video_count", "视频数量"),
        ("creator_username", "创建者"),
        ("url", "合集链接"),
        ("cover_url", "封面链接"),
    ],
    "info": [
        ("label", "字段"),
        ("value", "内容"),
    ],
}

URL_FIELDS = {"url", "cover_url", "profile_url", "play_url"}
WRAP_FIELDS = {"desc", "signature", "text", "hashtags", "value"}


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "_", name).strip(" ._")
    return cleaned[:60] or "export"


def _write_styled_sheet(
    ws,
    schema: list[tuple[str, str]],
    rows: list[dict[str, Any]],
) -> None:
    header_fill = PatternFill(start_color="161823", end_color="161823", fill_type="solid")
    header_font = Font(name="Microsoft YaHei", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Microsoft YaHei", size=10, color="1F2937")
    link_font = Font(name="Microsoft YaHei", size=10, color="2563EB", underline="single")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")

    headers = [label for _, label in schema]
    ws.append(headers)
    ws.row_dimensions[1].height = 28

    for col_idx in range(1, len(schema) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for row_idx, item in enumerate(rows, start=2):
        is_zebra = row_idx % 2 == 1
        for col_idx, (field, _) in enumerate(schema, start=1):
            raw_val = item.get(field, "")
            if isinstance(raw_val, bool):
                val: Any = "是" if raw_val else "否"
            elif raw_val is None:
                val = ""
            else:
                val = raw_val

            cell = ws.cell(row=row_idx, column=col_idx, value=val)
            cell.font = body_font
            if is_zebra:
                cell.fill = zebra_fill

            wrap = field in WRAP_FIELDS
            cell.alignment = Alignment(vertical="center", wrap_text=wrap)

            if field in URL_FIELDS and isinstance(val, str) and val.startswith(("http://", "https://")):
                cell.hyperlink = val
                cell.font = link_font

    # 自动计算列宽（控制在 12 ~ 55 字符）
    for col_idx, (field, label) in enumerate(schema, start=1):
        max_len = len(label) * 2
        for item in rows[:200]:
            val = item.get(field, "")
            text = str(val) if val is not None else ""
            # 中文字符宽度近似按 1.8 计算
            est = sum(1.8 if ord(ch) > 127 else 1.0 for ch in text[:120])
            if est > max_len:
                max_len = est
        width = max(12, min(55, int(max_len) + 4))
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    ws.freeze_panes = "A2"
    last_col = get_column_letter(len(schema))
    last_row = max(1, len(rows) + 1)
    ws.auto_filter.ref = f"A1:{last_col}{last_row}"


def export_result_to_excel(
    result_entry: dict[str, Any],
    selected_indices: Optional[list[int]] = None,
) -> tuple[bytes, str]:
    """将缓存的查询结果导出为美化后的 Excel (.xlsx) 字节流与文件名。"""
    data_type = result_entry.get("data_type", "videos")
    title = result_entry.get("title") or result_entry.get("module") or "导出数据"
    all_rows: list[dict[str, Any]] = result_entry.get("rows") or []

    if selected_indices is not None and data_type != "info":
        rows = [all_rows[i] for i in selected_indices if 0 <= i < len(all_rows)]
    else:
        rows = all_rows

    wb = Workbook()
    ws = wb.active
    ws.title = _safe_filename(title)[:30] or "数据"

    if data_type == "info":
        info_dict = result_entry.get("info") or {}
        label_map = result_entry.get("info_labels") or {}
        info_rows = [
            {"label": label_map.get(k, k), "value": ("是" if v is True else "否" if v is False else v)}
            for k, v in info_dict.items()
        ]
        _write_styled_sheet(ws, COLUMN_SCHEMAS["info"], info_rows)

        # 增加汇总信息页
        ws_meta = wb.create_sheet("汇总信息")
        meta_rows = [
            {"label": "模块名称", "value": result_entry.get("module", "")},
            {"label": "导出标题", "value": title},
            {"label": "查询时间", "value": result_entry.get("created_at", "")},
            {"label": "导出时间", "value": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
            {"label": "字段数量", "value": len(info_rows)},
        ]
        _write_styled_sheet(ws_meta, COLUMN_SCHEMAS["info"], meta_rows)
    else:
        schema = COLUMN_SCHEMAS.get(data_type, COLUMN_SCHEMAS["videos"])
        _write_styled_sheet(ws, schema, rows)

    buf = io.BytesIO()
    wb.save(buf)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"TikTok_{_safe_filename(title)}_{timestamp}.xlsx"
    return buf.getvalue(), filename
