"""Tests TDD : enrichissement pistes ffprobe, auto-sélection FR/VOSTFR et popup à la charte."""

from __future__ import annotations

from pathlib import Path

import httpx
import respx
from fastapi.testclient import TestClient

from src.services.player.dunehd_player import DuneHDPlayer, DuneHDTrack
from src.services.player.dunehd_tracker import (
    ActiveDuneSession,
    DuneHDTracker,
    dunehd_tracker,
)
from src.services.player.track_selector import (
    AudioTrackInfo,
    MediaTracks,
    SubtitleTrackInfo,
    build_display_tracks,
    choose_preferred_tracks,
    parse_ffprobe_streams,
)
from src.web.app import app
from src.web.routes.library import player as player_routes

DUNE_PROFILE = {
    "name": "DuneHD",
    "type": "dunehd",
    "ip": "192.168.1.4",
    "smb_movies_prefix": "smb://192.168.1.2/Films",
    "smb_series_prefix": "smb://192.168.1.2/Series TV",
}

# Extrait exact des streams ffprobe de Dark Matter (2024) - S01E03
_DARK_MATTER_STREAMS = [
    {
        "codec_type": "audio",
        "codec_name": "eac3",
        "channels": 6,
        "tags": {"language": "fre", "title": "French DDP 5.1"},
        "disposition": {"default": 1},
    },
    {
        "codec_type": "audio",
        "codec_name": "eac3",
        "channels": 6,
        "tags": {"language": "eng", "title": "English DDP 5.1"},
        "disposition": {"default": 0},
    },
    {
        "codec_type": "subtitle",
        "codec_name": "subrip",
        "tags": {"language": "fre", "title": "French Forced"},
        "disposition": {"default": 1, "forced": 1},
    },
    {
        "codec_type": "subtitle",
        "codec_name": "subrip",
        "tags": {"language": "fre", "title": "French"},
        "disposition": {"default": 0, "forced": 0, "hearing_impaired": 0},
    },
    {
        "codec_type": "subtitle",
        "codec_name": "subrip",
        "tags": {"language": "fre", "title": "French"},
        "disposition": {"default": 0, "forced": 0, "hearing_impaired": 1},
    },
    {
        "codec_type": "subtitle",
        "codec_name": "subrip",
        "tags": {"language": "eng", "title": "English"},
        "disposition": {"default": 0, "forced": 0, "hearing_impaired": 0},
    },
]


def test_parse_dark_matter_streams_produces_distinct_enriched_labels():
    tracks = parse_ffprobe_streams(_DARK_MATTER_STREAMS)
    assert [a.format_label() for a in tracks.audio] == [
        "FR · DDP 5.1",
        "EN · DDP 5.1",
    ]
    assert [s.format_label() for s in tracks.subtitles] == [
        "FR — Forcé",
        "FR — Complet",
        "FR — SDH",
        "EN — Complet",
    ]

    # Règle FR : audio FR + sous-titres FR Forcés
    sel = choose_preferred_tracks(tracks)
    assert sel.audio_index == 0
    assert sel.subtitle_index == 0


def test_choose_preferred_tracks_fr_without_forced_disables_subtitles():
    tracks = MediaTracks(
        audio=[
            AudioTrackInfo(index=0, lang="en", title="English DTS", is_default=True),
            AudioTrackInfo(index=1, lang="fr", title="VFQ AC3"),
            AudioTrackInfo(index=2, lang="fr", title="VFF DDP 5.1"),
            AudioTrackInfo(
                index=3, lang="fr", title="FR AD", is_audio_description=True
            ),
        ],
        subtitles=[
            SubtitleTrackInfo(index=0, lang="fr", title="French Full"),
            SubtitleTrackInfo(index=1, lang="en", title="English"),
        ],
    )
    sel = choose_preferred_tracks(tracks)
    # VFF prioritaire sur VFQ et jamais AD ; pas de Forcé -> -1 (Aucun)
    assert sel.audio_index == 2
    assert sel.subtitle_index == -1


def test_choose_preferred_tracks_vostfr_picks_original_and_fr_full():
    tracks = MediaTracks(
        audio=[
            AudioTrackInfo(index=0, lang="ja", title="Japanese", is_original=True),
            AudioTrackInfo(index=1, lang="en", title="English Dub"),
        ],
        subtitles=[
            SubtitleTrackInfo(
                index=0, lang="fr", title="French Forced", is_forced=True
            ),
            SubtitleTrackInfo(index=1, lang="fr", title="French SDH", is_sdh=True),
            SubtitleTrackInfo(index=2, lang="fr", title="French Full"),
        ],
    )
    sel = choose_preferred_tracks(tracks)
    assert sel.audio_index == 0
    assert sel.subtitle_index == 2


def test_build_display_tracks_deduplicates_identical_labels():
    dune_subs = [
        DuneHDTrack(index=0, lang="fre"),
        DuneHDTrack(index=1, lang="fre"),
    ]
    probed = [
        SubtitleTrackInfo(index=0, lang="fr", codec="subrip"),
        SubtitleTrackInfo(index=1, lang="fr", codec="hdmv_pgs_subtitle"),
    ]
    display = build_display_tracks(dune_subs, probed)
    assert display == [
        {"index": 0, "label": "FR — Complet (SRT)"},
        {"index": 1, "label": "FR — Complet (PGS)"},
    ]


@respx.mock
def test_dunehd_tracker_applies_pending_audio_and_subtitle_once():
    xml_v6_eng_no_sub = (
        '<?xml version="1.0" ?>'
        "<command_result>"
        '<param name="protocol_version" value="6"/>'
        '<param name="player_state" value="file_playback"/>'
        '<param name="playback_state" value="playing"/>'
        '<param name="playback_speed" value="256"/>'
        '<param name="playback_position" value="10"/>'
        '<param name="playback_duration" value="2800"/>'
        '<param name="audio_track" value="1"/>'
        '<param name="audio_track.0.lang" value="fre"/>'
        '<param name="audio_track.1.lang" value="eng"/>'
        '<param name="subtitles_track" value="1"/>'
        '<param name="subtitles_track.0.lang" value="fre"/>'
        '<param name="subtitles_track.1.lang" value="fre"/>'
        "</command_result>"
    )
    xml_ok = (
        '<?xml version="1.0" ?>'
        "<command_result>"
        '<param name="protocol_version" value="6"/>'
        '<param name="player_state" value="file_playback"/>'
        "</command_result>"
    )
    route = respx.get("http://192.168.1.4/cgi-bin/do").mock(
        side_effect=[
            httpx.Response(200, text=xml_v6_eng_no_sub),  # status
            httpx.Response(200, text=xml_ok),  # set_audio_track(0)
            httpx.Response(200, text=xml_ok),  # set_subtitle_track(0)
            httpx.Response(
                200, text=xml_v6_eng_no_sub
            ),  # 2e poll : plus rien à appliquer
        ]
    )
    tracker = DuneHDTracker()
    sess = ActiveDuneSession(
        profile=DUNE_PROFILE,
        viewer_name="JP",
        entity_type="episode",
        entity_id=3501,
        title="Dark Matter — S01E03",
        pending_audio_track=0,
        pending_subtitle_track=0,
    )
    tracker.set_active_session(sess)

    assert tracker.poll_once() is True
    assert sess.pending_audio_track is None
    assert sess.pending_subtitle_track is None
    sent = [dict(c.request.url.params) for c in route.calls]
    assert {"cmd": "set_playback_state", "audio_track": "0"} in sent
    assert {"cmd": "set_playback_state", "subtitles_track": "0"} in sent

    # 2e poll : ne renvoie pas de set_playback_state
    before = len(route.calls)
    assert tracker.poll_once() is True
    assert len(route.calls) == before + 1


@respx.mock
def test_dunehd_bar_renders_custom_themed_picker_with_enriched_labels():
    xml_status = (
        '<?xml version="1.0" ?>'
        "<command_result>"
        '<param name="protocol_version" value="6"/>'
        '<param name="player_state" value="file_playback"/>'
        '<param name="playback_state" value="playing"/>'
        '<param name="playback_speed" value="256"/>'
        '<param name="playback_position" value="1418"/>'
        '<param name="playback_duration" value="2976"/>'
        '<param name="audio_track" value="0"/>'
        '<param name="audio_track.0.lang" value="fre"/>'
        '<param name="audio_track.1.lang" value="eng"/>'
        '<param name="subtitles_track" value="0"/>'
        '<param name="subtitles_track.0.lang" value="fre"/>'
        '<param name="subtitles_track.1.lang" value="fre"/>'
        '<param name="subtitles_track.2.lang" value="fre"/>'
        '<param name="subtitles_track.3.lang" value="eng"/>'
        "</command_result>"
    )
    respx.get("http://192.168.1.4/cgi-bin/do").mock(
        return_value=httpx.Response(200, text=xml_status)
    )
    tracks = parse_ffprobe_streams(_DARK_MATTER_STREAMS)
    dunehd_tracker.set_active_session(
        ActiveDuneSession(
            profile=DUNE_PROFILE,
            viewer_name="JP",
            entity_type="episode",
            entity_id=3501,
            title="Dark Matter — S01E03",
            media_tracks=tracks,
        )
    )
    try:
        client = TestClient(app, client=("192.168.1.9", 50000))
        resp = client.get("/remote/dunehd/bar")
        assert resp.status_code == 200
        html = resp.text
        # Plus aucun <select> natif du navigateur !
        assert "<select" not in html
        assert "dunehd-picker-menu" in html
        assert "FR · DDP 5.1" in html
        assert "EN · DDP 5.1" in html
        assert "FR — Forcé" in html
        assert "FR — Complet" in html
        assert "FR — SDH" in html
        assert "EN — Complet" in html
    finally:
        dunehd_tracker.set_active_session(None)


def test_mpv_track_args_respects_fr_forced_and_vostfr(monkeypatch):
    dm_tracks = parse_ffprobe_streams(_DARK_MATTER_STREAMS)
    monkeypatch.setattr(player_routes, "probe_media_tracks", lambda _p: dm_tracks)
    assert player_routes._mpv_track_args(Path("/tmp/fake.mkv")) == [
        "--aid=1",
        "--sid=1",
    ]

    vost_tracks = MediaTracks(
        audio=[AudioTrackInfo(index=0, lang="en", is_original=True)],
        subtitles=[
            SubtitleTrackInfo(index=0, lang="en"),
            SubtitleTrackInfo(index=1, lang="fr", title="French Full"),
        ],
    )
    monkeypatch.setattr(player_routes, "probe_media_tracks", lambda _p: vost_tracks)
    assert player_routes._mpv_track_args(Path("/tmp/fake.mkv")) == [
        "--aid=1",
        "--sid=2",
    ]


@respx.mock
def test_dunehd_disable_subtitles_falls_back_to_subtitles_enabled_zero():
    xml_fail = (
        '<?xml version="1.0" ?>'
        "<command_result>"
        '<param name="command_status" value="failed"/>'
        "</command_result>"
    )
    xml_ok = (
        '<?xml version="1.0" ?>'
        "<command_result>"
        '<param name="protocol_version" value="6"/>'
        '<param name="player_state" value="file_playback"/>'
        "</command_result>"
    )
    route = respx.get("http://192.168.1.4/cgi-bin/do").mock(
        side_effect=[
            httpx.Response(200, text=xml_fail),
            httpx.Response(200, text=xml_ok),
        ]
    )
    res = DuneHDPlayer(DUNE_PROFILE).set_subtitle_track(-1)
    assert res.ok is True
    assert route.calls[-1].request.url.params["subtitles_enabled"] == "0"
