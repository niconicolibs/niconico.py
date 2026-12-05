"""Tests for Niconico watch API requests."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from niconico import NicoNico
from niconico.exceptions import CommentAPIError, NicoAPIError, WatchAPIError
from niconico.objects.video.watch import WatchAPIData, WatchAPIResponse


def test_get_watch_data_sends_required_client_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """Watch data requests identify the supported NVPC client protocol."""
    client = NicoNico()
    calls: list[str] = []
    request_captured = RuntimeError()

    def capture_request(url: str) -> None:
        calls.append(url)
        raise request_captured

    monkeypatch.setattr(client, "get", capture_request)

    with pytest.raises(RuntimeError):
        client.video.watch.get_watch_data("sm9")

    assert calls == [
        "https://www.nicovideo.jp/watch/sm9?responseType=json&nvpcClientVersion=1",
    ]


def test_watch_identifier_injection_is_rejected_before_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Caller-supplied video IDs cannot escape their path or query component."""
    client = NicoNico()
    get = Mock()
    monkeypatch.setattr(client, "get", get)
    injected_id = "../users/me/likes/items?videoId=sm9#"

    with pytest.raises(NicoAPIError, match="invalid Watch API video ID"):
        client.video.watch.get_watch_data(injected_id)
    with pytest.raises(NicoAPIError, match="invalid Watch API video ID"):
        client.video.watch.get_thread_key(injected_id)

    get.assert_not_called()


def test_get_watch_data_normalizes_watch_v4(monkeypatch: pytest.MonkeyPatch) -> None:
    """Current Watch V4 responses retain the stable WatchData interface."""
    fixture_path = Path(__file__).parent / "fixtures" / "watch_v4.json"
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    series_id = 123
    response = Mock(status_code=200)
    response.json.return_value = payload
    lazy_response = Mock(status_code=200)
    lazy_response.json.return_value = {
        "meta": {"status": 200},
        "data": {
            "owner": {
                "type": "user",
                "visibility": "visible",
                "id": 4,
                "nickname": "Lazy fixture user",
                "icon": {"url": "https://example.invalid/icon.png"},
                "follow": {"isFollowing": True},
                "ownedChannel": {
                    "id": "ch123",
                    "name": "Fixture owned channel",
                    "url": "https://example.invalid/channel",
                },
                "currentLive": None,
                "upcomingVideoLive": None,
            },
            "ranking": {
                "teiban": {"featuredKey": "fixture-feature", "label": "定番", "rank": 1},
            },
            "series": {
                "id": series_id,
                "title": "Fixture series",
                "description": "",
                "thumbnailUrl": "https://example.invalid/series.png",
                "video": {"prev": None, "next": None, "first": None},
            },
            "waku": {"information": []},
        },
    }
    client = NicoNico()
    monkeypatch.setattr(client, "get", Mock(return_value=response))
    post = Mock(return_value=lazy_response)
    monkeypatch.setattr(client, "post", post)

    watch_data = client.video.watch.get_watch_data("sm9")

    post.assert_called_once_with(
        "https://nvapi.nicovideo.jp/v4/watch/lazy/sm9",
        json={"actionTrackId": "fixture-track-id", "keyToken": "fixture-lazy-key"},
        allow_redirects=False,
    )

    assert watch_data.video.id_ == "sm9"
    assert watch_data.owner is not None
    assert watch_data.owner.nickname == "Lazy fixture user"
    assert watch_data.owner.icon_url == "https://example.invalid/icon.png"
    assert watch_data.owner.channel is not None
    assert watch_data.owner.channel.id_ == "ch123"
    assert watch_data.owner.viewer is not None
    assert watch_data.owner.viewer.is_following
    assert watch_data.owner.is_videos_public is None
    assert any(tag.name == "陰陽師" for tag in watch_data.tag.items)
    assert watch_data.media.domand.access_right_key == "fixture-access-right-key"
    assert watch_data.media.domand.videos[0].recommended_highest_audio_quality_level == 1
    assert watch_data.comment.threads[1].is_default_post_target
    easy_thread = next(thread for thread in watch_data.comment.threads if thread.fork_label == "easy")
    assert easy_thread.is_easy_comment_post_target
    assert not easy_thread.is_default_post_target
    assert watch_data.comment.layers[1].thread_ids[0].fork_label == "main"
    assert watch_data.comment.nv_comment.thread_key == "thread-key"
    assert watch_data.video.thumbnail.url == "https://nicovideo.cdn.nimg.jp/thumbnails/9/9"
    assert watch_data.video.is_private is False
    assert watch_data.video.rating.is_adult is False
    assert watch_data.easy_comment.phrases == []
    assert watch_data.ranking.popular_tag == []
    assert watch_data.ranking.teiban is not None
    assert watch_data.ranking.teiban.featured_key == "fixture-feature"
    assert watch_data.series is not None
    assert watch_data.series.id_ == series_id
    assert watch_data.waku == {"information": []}
    assert watch_data.system.is_peak_time is False
    expected_outputs = {
        "360p": ["video-h264-360p", "audio-aac-128kbps"],
    }
    assert client.video.watch.get_outputs(watch_data) == expected_outputs

    payload["data"]["response"] = watch_data.model_dump(by_alias=True)
    reparsed = WatchAPIResponse[WatchAPIData].model_validate(payload).data.response
    assert reparsed == watch_data


def test_normalized_watch_v4_supports_hls_and_comments(monkeypatch: pytest.MonkeyPatch) -> None:
    """Normalized V4 media and comment fields drive their existing request contracts."""
    fixture_path = Path(__file__).parent / "fixtures" / "watch_v4.json"
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    watch_data = WatchAPIResponse[WatchAPIData].model_validate(payload).data.response
    client = NicoNico()
    output_ids = ["video-h264-360p", "audio-aac-128kbps"]

    hls_response = Mock(status_code=201)
    hls_response.json.return_value = {
        "meta": {"status": 201},
        "data": {"contentUrl": "https://example.invalid/playlist.m3u8"},
    }
    hls_post = Mock(return_value=hls_response)
    monkeypatch.setattr(client, "post", hls_post)
    assert client.video.watch.get_hls_content_url(watch_data, [output_ids]) == "https://example.invalid/playlist.m3u8"
    hls_post.assert_called_once_with(
        "https://nvapi.nicovideo.jp/v1/watch/sm9/access-rights/hls?actionTrackId=fixture-track-id",
        json={"outputs": [output_ids]},
        headers={"X-Access-Right-Key": "fixture-access-right-key"},
        allow_redirects=False,
    )

    comment_response = Mock()
    comment_response.json.return_value = {
        "meta": {"status": 200},
        "data": {"globalComments": [], "threads": []},
    }
    comment_post = Mock(return_value=comment_response)
    monkeypatch.setattr(client, "post", comment_post)
    assert client.video.watch.get_comments(watch_data) is not None
    comment_post.assert_called_once()
    comment_args, comment_kwargs = comment_post.call_args
    assert comment_args == ("https://public.nvcomment.nicovideo.jp/v1/threads",)
    assert comment_kwargs["allow_redirects"] is False
    assert json.loads(comment_kwargs["data"]) == {
        "threadKey": "thread-key",
        "params": {
            "targets": [
                {"id": "1173108780", "fork": "owner"},
                {"id": "1173108780", "fork": "main"},
                {"id": "1173108780", "fork": "easy"},
            ],
            "language": "ja-jp",
        },
        "additionals": {},
    }


def test_storyboard_request_uses_fixed_target_and_disables_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Storyboard access uses the fixed NvAPI target without redirect replay."""
    fixture_path = Path(__file__).parent / "fixtures" / "watch_v4.json"
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    watch_data = WatchAPIResponse[WatchAPIData].model_validate(payload).data.response
    watch_data.media.domand.is_storyboard_available = True
    response = Mock(status_code=201)
    response.json.return_value = {
        "meta": {"status": 201},
        "data": {"contentUrl": "https://example.invalid/storyboard.json"},
    }
    client = NicoNico()
    client.logined = True
    client.premium = True
    post = Mock(return_value=response)
    monkeypatch.setattr(client, "post", post)

    assert client.video.watch.get_storyboard_url(watch_data) == "https://example.invalid/storyboard.json"
    post.assert_called_once_with(
        "https://nvapi.nicovideo.jp/v1/watch/sm9/access-rights/storyboard?actionTrackId=fixture-track-id",
        headers={"X-Access-Right-Key": "fixture-access-right-key"},
        allow_redirects=False,
    )


def test_watch_requests_encode_query_and_reject_untrusted_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Untrusted Watch metadata cannot repoint authenticated POST requests."""
    fixture_path = Path(__file__).parent / "fixtures" / "watch_v4.json"
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    watch_data = WatchAPIResponse[WatchAPIData].model_validate(payload).data.response
    client = NicoNico()
    post = Mock(return_value=Mock(status_code=400))
    monkeypatch.setattr(client, "post", post)

    watch_data.client.watch_track_id = "track&id=sm1#fragment"
    assert client.video.watch.get_hls_content_url(watch_data, [["video", "audio"]]) is None
    assert post.call_args.args == (
        "https://nvapi.nicovideo.jp/v1/watch/sm9/access-rights/hls?actionTrackId=track%26id%3Dsm1%23fragment",
    )

    post.reset_mock()
    watch_data.client.watch_id = "../users/me/likes/items?videoId=sm9#"
    with pytest.raises(NicoAPIError, match="invalid Watch API video ID"):
        client.video.watch.get_hls_content_url(watch_data, [["video", "audio"]])
    post.assert_not_called()

    untrusted_comment_servers = [
        "https://nvapi.nicovideo.jp/v1/users/me/likes/items?videoId=sm9#fragment",
        "https://public.nvcomment.nicovideo.jp/v1/users/me/likes/items?videoId=sm9",
    ]
    for server in untrusted_comment_servers:
        watch_data.comment.nv_comment.server = server
        with pytest.raises(CommentAPIError, match="untrusted comment server URL"):
            client.video.watch.get_comments(watch_data)
    post.assert_not_called()


def test_get_watch_data_ignores_invalid_lazy_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    """Schema drift in optional lazy data does not hide otherwise usable watch data."""
    fixture_path = Path(__file__).parent / "fixtures" / "watch_v4.json"
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    response = Mock(status_code=200)
    response.json.return_value = payload
    lazy_response = Mock(status_code=200)
    lazy_response.json.return_value = {
        "meta": {"status": 200},
        "data": {"owner": None, "ranking": {}, "series": {"id": "invalid"}, "waku": None},
    }
    client = NicoNico()
    monkeypatch.setattr(client, "get", Mock(return_value=response))
    monkeypatch.setattr(client, "post", Mock(return_value=lazy_response))

    watch_data = client.video.watch.get_watch_data("sm9")

    assert watch_data.owner is not None
    assert watch_data.owner.nickname == "中の"
    assert watch_data.series is None


def test_get_watch_data_skips_lazy_request_without_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Partially rolled-out V4 payloads remain usable without a lazy auth key."""
    fixture_path = Path(__file__).parent / "fixtures" / "watch_v4.json"
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    source = payload["data"]["response"]["$watchV4"]["data"]
    del source["lazy"]["authKey"]
    response = Mock(status_code=200)
    response.json.return_value = payload
    client = NicoNico()
    monkeypatch.setattr(client, "get", Mock(return_value=response))
    post = Mock()
    monkeypatch.setattr(client, "post", post)

    watch_data = client.video.watch.get_watch_data("sm9")

    post.assert_not_called()
    assert watch_data.owner is not None
    assert watch_data.owner.nickname == "中の"


def test_get_watch_data_rejects_lazy_redirect_and_preserves_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lazy redirects are rejected without hiding JSON-LD channel metadata."""
    fixture_path = Path(__file__).parent / "fixtures" / "watch_v4.json"
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    source = payload["data"]["response"]["$watchV4"]["data"]
    source["metadata"]["jsonLd"]["owner"] = {
        "id": "ch2632720",
        "type": "channel",
        "name": "Fixture channel",
        "iconUrl": "https://example.invalid/channel.png",
    }
    source["video"]["isChannelVideo"] = True
    response = Mock(status_code=200)
    response.json.return_value = payload
    client = NicoNico()
    monkeypatch.setattr(client, "get", Mock(return_value=response))
    post = Mock(return_value=Mock(status_code=307))
    monkeypatch.setattr(client, "post", post)

    watch_data = client.video.watch.get_watch_data("so47120485")

    post.assert_called_once_with(
        "https://nvapi.nicovideo.jp/v4/watch/lazy/sm9",
        json={"actionTrackId": "fixture-track-id", "keyToken": "fixture-lazy-key"},
        allow_redirects=False,
    )
    assert watch_data.owner is None
    assert watch_data.channel is not None
    assert watch_data.channel.id_ == "ch2632720"
    assert watch_data.channel.name == "Fixture channel"
    assert watch_data.channel.thumbnail.url == "https://example.invalid/channel.png"
    assert watch_data.channel.viewer is None


def test_get_watch_data_normalizes_lazy_channel_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lazy channel owners populate the stable channel field."""
    fixture_path = Path(__file__).parent / "fixtures" / "watch_v4.json"
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    response = Mock(status_code=200)
    response.json.return_value = payload
    lazy_response = Mock(status_code=200)
    lazy_response.json.return_value = {
        "meta": {"status": 200},
        "data": {
            "owner": {
                "type": "channel",
                "visibility": "visible",
                "id": "ch2632720",
                "name": "Fixture channel",
                "isOfficialAnime": True,
                "isDisplayAdBanner": False,
                "thumbnail": {
                    "url": "https://example.invalid/channel.png",
                    "smallUrl": "https://example.invalid/channel-small.png",
                },
                "follow": None,
            },
            "ranking": {"teiban": None},
            "series": None,
            "waku": None,
        },
    }
    client = NicoNico()
    monkeypatch.setattr(client, "get", Mock(return_value=response))
    monkeypatch.setattr(client, "post", Mock(return_value=lazy_response))

    watch_data = client.video.watch.get_watch_data("so47120485")

    assert watch_data.owner is None
    assert watch_data.channel is not None
    assert watch_data.channel.id_ == "ch2632720"
    assert watch_data.channel.name == "Fixture channel"
    assert watch_data.channel.is_official_anime
    assert watch_data.channel.thumbnail.small_url == "https://example.invalid/channel-small.png"


def test_get_watch_data_accepts_current_error_response(monkeypatch: pytest.MonkeyPatch) -> None:
    """Current Watch API errors remain exposed as WatchAPIError."""
    not_found = 404
    payload = {
        "meta": {"status": not_found, "code": "HTTP_404"},
        "data": {
            "metadata": {"title": "ニコニコ動画", "metaTags": [], "linkTags": [], "jsonLds": []},
            "googleTagManager": None,
            "response": {
                "statusCode": not_found,
                "errorCode": "NOT_FOUND",
                "reasonCode": "NOT_FOUND",
                "deletedMessage": None,
                "publishScheduledAt": None,
                "dataSet": None,
            },
        },
    }
    response = Mock(status_code=not_found)
    response.json.return_value = payload
    client = NicoNico()
    monkeypatch.setattr(client, "get", Mock(return_value=response))

    with pytest.raises(WatchAPIError) as exc_info:
        client.video.watch.get_watch_data("sm999999999")

    error = exc_info.value.response
    assert error.status_code == not_found
    assert error.error_code == "NOT_FOUND"
    assert error.is_custom_error is False
    assert error.community_link is None
    assert error.data is None
