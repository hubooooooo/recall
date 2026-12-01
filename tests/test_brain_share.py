"""Share-text parsing: find the link, identify the platform, normalise to one identity."""
import pytest

from app.brain.collectors.share import NotALink, extract_url, parse_share, parse_url


@pytest.mark.parametrize("text,platform,external_id,canonical", [
    ("【30分钟浅析大模型底层原理】 https://www.bilibili.com/video/BV16sagzZECs/?share_source=copy&vd_source=abc",
     "bilibili", "BV16sagzZECs", "https://www.bilibili.com/video/BV16sagzZECs"),
    ("https://m.bilibili.com/video/BV16sagzZECs?p=3", "bilibili", "BV16sagzZECs?p=3",
     "https://www.bilibili.com/video/BV16sagzZECs?p=3"),
    ("https://youtu.be/zjkBMFhNj_g?si=XYZ", "youtube", "zjkBMFhNj_g", "https://www.youtube.com/watch?v=zjkBMFhNj_g"),
    ("看这个 https://www.youtube.com/watch?v=zjkBMFhNj_g&t=30s", "youtube", "zjkBMFhNj_g",
     "https://www.youtube.com/watch?v=zjkBMFhNj_g"),
    ("https://youtube.com/shorts/abcDEF12345", "youtube", "abcDEF12345", "https://www.youtube.com/watch?v=abcDEF12345"),
    ("https://www.douyin.com/video/7585920410768772403", "douyin", "7585920410768772403",
     "https://www.douyin.com/video/7585920410768772403"),
    ("https://www.douyin.com/jingxuan?modal_id=7585920410768772403", "douyin", "7585920410768772403",
     "https://www.douyin.com/video/7585920410768772403"),
    ("https://www.xiaoyuzhoufm.com/episode/669628d78fcadceb90ad6796?s=abc", "xiaoyuzhou",
     "669628d78fcadceb90ad6796", "https://www.xiaoyuzhoufm.com/episode/669628d78fcadceb90ad6796"),
    ("https://twitter.com/karpathy/status/1234567890123?s=20", "x", "1234567890123", "https://x.com/i/status/1234567890123"),
])
def test_known_platforms(text, platform, external_id, canonical):
    link = parse_share(text, resolve=False)
    assert (link.platform, link.external_id, link.canonical_url) == (platform, external_id, canonical)


def test_web_links_drop_tracking_and_are_stable():
    a = parse_url("https://Example.com/post/1?utm_source=x&id=7#top")
    b = parse_url("https://example.com/post/1?id=7")
    assert a.platform == "web" and a == b and a.canonical_url == "https://example.com/post/1?id=7"


def test_url_extracted_from_chinese_share_text():
    text = "7.99 复制打开抖音，看看【大模型】https://v.douyin.com/iAbCdEf/ 复制此链接，打开Dou音搜索"
    assert extract_url(text) == "https://v.douyin.com/iAbCdEf/"


def test_no_link_is_rejected():
    with pytest.raises(NotALink):
        parse_share("只有文字没有链接")


def test_short_links_are_resolved(monkeypatch):
    from app.brain.collectors import share
    monkeypatch.setattr(share, "resolve_short_link",
                        lambda url: "https://www.bilibili.com/video/BV16sagzZECs/?share_medium=iphone")
    assert parse_share("【标题】 https://b23.tv/AbCdEf").external_id == "BV16sagzZECs"
