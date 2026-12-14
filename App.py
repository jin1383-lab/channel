import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote

import pandas as pd
import requests
import streamlit as st

API = "https://www.googleapis.com/youtube/v3"
KST = timezone(timedelta(hours=9))
SHORTS_MAX_SEC = 180  # 숏폼 기준: 3분 이하
CHANNEL_FILE = Path(__file__).with_name("channels.json")

PERIODS = {"1일": 1, "3일": 3, "1주일": 7, "1개월": 30, "3개월": 90, "6개월": 180, "1년": 365}

st.set_page_config(page_title="YouTube 내 채널 검색기", page_icon="📊", layout="wide")


# ---------- API 키 ----------
def get_api_key():
    try:
        if "YOUTUBE_API_KEY" in st.secrets:
            return st.secrets["YOUTUBE_API_KEY"]
    except Exception:
        pass
    return os.environ.get("YOUTUBE_API_KEY", "")


# ---------- 채널 목록 저장 ----------
def load_channels():
    try:
        return json.loads(CHANNEL_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_channels(channels):
    try:
        CHANNEL_FILE.write_text(json.dumps(channels, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        st.warning("채널 목록을 파일에 저장하지 못했습니다. 이번 접속에서만 유지됩니다.")


# ---------- 유틸 ----------
def parse_duration(s):
    """ISO 8601 길이(PT1M5S 등) -> 초"""
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", s or "")
    if not m:
        return 0
    d, h, mi, sec = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + sec


def fmt_duration(sec):
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def to_datetime(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def channel_params(text):
    """채널 주소 / @핸들 / 채널 ID -> channels API 조회 조건"""
    text = unquote(text.strip())
    m = re.search(r"(UC[\w-]{22})", text)
    if m:
        return {"id": m.group(1)}
    m = re.search(r"youtube\.com/user/([^/?#\s]+)", text)
    if m:
        return {"forUsername": m.group(1)}
    m = re.search(r"@([^/?#\s]+)", text)
    if m:
        return {"forHandle": "@" + m.group(1)}
    if "/" not in text and " " not in text:
        return {"forHandle": "@" + text}
    return None


# ---------- YouTube API ----------
def call(key, endpoint, params):
    r = requests.get(f"{API}/{endpoint}", params={**params, "key": key}, timeout=30)
    if r.status_code != 200:
        try:
            msg = r.json()["error"]["message"]
        except Exception:
            msg = r.text
        raise RuntimeError(f"API 오류 ({r.status_code}): {msg}")
    return r.json()


def find_channel(key, text):
    params = channel_params(text)
    if not params:
        return None
    data = call(key, "channels", {"part": "snippet,contentDetails", **params})
    if not data.get("items"):
        return None
    it = data["items"][0]
    return it["id"], {
        "name": it["snippet"]["title"],
        "uploads": it["contentDetails"]["relatedPlaylists"]["uploads"],
    }


def upload_ids(key, playlist_id, start_dt, end_dt):
    """업로드 목록(최신순)에서 start_dt 이상, end_dt 미만인 영상 ID만 수집"""
    ids, token = [], None
    while True:
        params = {"part": "contentDetails", "playlistId": playlist_id, "maxResults": 50}
        if token:
            params["pageToken"] = token
        try:
            data = call(key, "playlistItems", params)
        except RuntimeError as e:
            if "(404)" in str(e):  # 업로드 영상이 없는 채널
                return ids
            raise
        dates = [(it["contentDetails"]["videoId"], to_datetime(it["contentDetails"]["videoPublishedAt"]))
                 for it in data.get("items", []) if it["contentDetails"].get("videoPublishedAt")]
        ids += [vid for vid, pub in dates if pub >= start_dt and (end_dt is None or pub < end_dt)]
        token = data.get("nextPageToken")
        # 페이지 전체가 시작일보다 오래되면 더 볼 필요 없음
        if not token or (dates and all(pub < start_dt for _, pub in dates)):
            return ids


@st.cache_data(ttl=3600, show_spinner=False)
def fetch(key, playlist_ids, start_dt, end_dt, form):
    ids = []
    for pid in playlist_ids:
        ids += upload_ids(key, pid, start_dt, end_dt)

    rows = []
    for i in range(0, len(ids), 50):
        data = call(key, "videos", {
            "part": "snippet,statistics,contentDetails",
            "id": ",".join(ids[i:i + 50]),
        })
        for it in data.get("items", []):
            sec = parse_duration(it["contentDetails"].get("duration"))
            if form == "short" and not (0 < sec <= SHORTS_MAX_SEC):
                continue
            if form == "long" and sec <= SHORTS_MAX_SEC:
                continue
            st_, sn = it.get("statistics", {}), it["snippet"]
            pub = to_datetime(sn["publishedAt"]).astimezone(KST)
            thumbs = sn.get("thumbnails", {})
            thumb = (thumbs.get("medium") or thumbs.get("high") or thumbs.get("default") or {}).get("url", "")
            rows.append({
                "썸네일": thumb,
                "제목": sn["title"],
                "채널": sn["channelTitle"],
                "업로드일": pub.strftime("%Y-%m-%d %H:%M"),
                "길이": fmt_duration(sec),
                "조회수": int(st_.get("viewCount", 0)),
                "댓글수": int(st_["commentCount"]) if "commentCount" in st_ else None,
                "좋아요수": int(st_["likeCount"]) if "likeCount" in st_ else None,
                "링크": f"https://www.youtube.com/watch?v={it['id']}",
                "_검색": " ".join([sn["title"], sn.get("description", ""), *sn.get("tags", [])]).lower(),
            })
    return pd.DataFrame(rows)


# ---------- UI ----------
st.title("📊 YouTube 내 채널 검색기")
st.caption("추가한 채널 안에서만 기간·영상 형식별로 조회수 · 댓글수 · 좋아요수를 조회합니다.")

if "channels" not in st.session_state:
    st.session_state["channels"] = load_channels()
channels = st.session_state["channels"]

with st.sidebar:
    api_key = get_api_key()
    if not api_key:
        api_key = st.text_input("YouTube API Key", type="password")

    st.header("내 채널")
    with st.form("add_channel", clear_on_submit=True):
        new_text = st.text_area("채널 주소 또는 @핸들 (한 줄에 하나)")
        add = st.form_submit_button("채널 추가", use_container_width=True)

    if add:
        if not api_key:
            st.error("API 키를 먼저 입력해 주세요.")
        else:
            for line in filter(str.strip, new_text.splitlines()):
                try:
                    found = find_channel(api_key, line)
                except RuntimeError as e:
                    st.error(str(e))
                    break
                if found:
                    channels[found[0]] = found[1]
                else:
                    st.error(f"채널을 찾지 못했습니다: {line}")
            save_channels(channels)

    with st.expander(f"등록된 채널 {len(channels)}개"):
        for cid, ch in list(channels.items()):
            c1, c2 = st.columns([4, 1])
            c1.write(ch["name"])
            if c2.button("✕", key=f"del_{cid}"):
                del channels[cid]
                save_channels(channels)
                st.rerun()

    st.header("검색 조건")
    selected = st.multiselect("검색할 채널 (비우면 전체)", list(channels),
                              format_func=lambda c: channels[c]["name"])
    query = st.text_input("검색어 (비우면 모든 영상)")
    form_label = st.radio("영상 형식", ["숏폼", "롱폼"], horizontal=True)
    period = st.selectbox("업로드 기간", [*PERIODS, "직접 지정"], index=2)
    if period == "직접 지정":
        this = datetime.now(KST)
        years = list(range(this.year, 2004, -1))  # 유튜브 시작: 2005년
        months = list(range(1, 13))
        c1, c2 = st.columns(2)
        y1 = c1.selectbox("시작 연도", years, format_func=lambda y: f"{y}년")
        m1 = c2.selectbox("시작 월", months, format_func=lambda m: f"{m}월")
        c3, c4 = st.columns(2)
        y2 = c3.selectbox("종료 연도", years, format_func=lambda y: f"{y}년")
        m2 = c4.selectbox("종료 월", months, index=this.month - 1, format_func=lambda m: f"{m}월")
    min_views = st.number_input("최소 조회수", min_value=0, value=0, step=100000)

    run = st.button("검색", type="primary", use_container_width=True)
    st.caption("버전 v6 (내 채널 검색)")

if run:
    if not api_key:
        st.error("API 키를 입력하거나 secrets에 설정해 주세요.")
    elif not channels:
        st.error("먼저 채널을 추가해 주세요.")
    elif period == "직접 지정" and (y1, m1) > (y2, m2):
        st.error("시작 연월이 종료 연월보다 늦습니다.")
    else:
        if period == "직접 지정":
            # 한국 시간 기준: 시작 월 1일 0시 ~ 종료 월 말일 끝까지
            start_dt = datetime(y1, m1, 1, tzinfo=KST)
            end_dt = datetime(y2 + m2 // 12, m2 % 12 + 1, 1, tzinfo=KST)
            label = f"{y1}.{m1:02d} ~ {y2}.{m2:02d}"
        else:
            # 현재 시각 기준 N일 전 (캐시가 잘 먹도록 시 단위로 내림)
            start_dt = (datetime.now(timezone.utc) - timedelta(days=PERIODS[period])).replace(
                minute=0, second=0, microsecond=0)
            end_dt = None
            label = f"최근 {period}"
        targets = tuple(channels[c]["uploads"] for c in (selected or channels))
        try:
            with st.spinner("조회 중..."):
                df = fetch(api_key, targets, start_dt, end_dt, "short" if form_label == "숏폼" else "long")
            # 검색어는 제목·설명·태그에서 찾음 (띄어쓰기한 단어는 모두 포함)
            for word in query.lower().split():
                if not df.empty:
                    df = df[df["_검색"].str.contains(word, regex=False)]
            st.session_state["df"] = df
            st.session_state["meta"] = f"채널 {len(targets)}개 · {form_label} · {label}"
        except RuntimeError as e:
            st.error(str(e))

df = st.session_state.get("df")
if df is not None:
    if df.empty:
        st.info("검색 결과가 없습니다.")
    else:
        st.subheader(st.session_state.get("meta", ""))
        f = df[df["조회수"] >= min_views]

        if f.empty:
            st.info(f"조회수 {min_views:,} 이상인 영상이 없습니다. 사이드바에서 최소 조회수를 낮춰 보세요. "
                    f"(검색된 영상 {len(df)}개)")
        else:
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("영상 수", f"{len(f):,}")
            m2.metric("총 조회수", f"{int(f['조회수'].sum()):,}")
            m3.metric("총 댓글수", f"{int(f['댓글수'].sum()):,}")
            m4.metric("총 좋아요수", f"{int(f['좋아요수'].sum()):,}")

            sort_col = st.radio("정렬 기준", ["조회수", "댓글수", "좋아요수", "업로드일"], horizontal=True)
            f = f.sort_values(sort_col, ascending=False, na_position="last")

            def n(v):
                return "비공개" if pd.isna(v) else f"{int(v):,}"

            # ---------- 카드형 결과 ----------
            for i in range(0, len(f), 3):
                cols = st.columns(3)
                for col, (_, r) in zip(cols, f.iloc[i:i + 3].iterrows()):
                    with col:
                        if r["썸네일"]:
                            st.image(r["썸네일"], use_container_width=True)
                        st.markdown(f"**[{r['제목']}]({r['링크']})**")
                        st.caption(f"{r['채널']} · {r['업로드일']} · {r['길이']}")
                        st.write(f"👁 {n(r['조회수'])}  💬 {n(r['댓글수'])}  👍 {n(r['좋아요수'])}")

            st.download_button(
                "CSV 다운로드",
                f.drop(columns="_검색").to_csv(index=False).encode("utf-8-sig"),
                file_name="youtube_result.csv",
                mime="text/csv",
            )
