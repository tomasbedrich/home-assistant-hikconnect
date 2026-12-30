import asyncio
import io
from collections import namedtuple
from fractions import Fraction
from unittest.mock import AsyncMock, MagicMock, patch

import av
import numpy as np
import pytest
from hikconnect.exceptions import SnapshotError
from homeassistant.components.camera import async_get_image
from homeassistant.core import HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hikconnect.const import DOMAIN

JPEG = b"\xff\xd8jpeg"
# same shape as hikconnect.stream.Frame
Frame = namedtuple("Frame", "codec pts data keyframe")


def _h264_frames(count=50, fps=25):
    """Encode a moving gradient as Annex-B H.264 access units."""
    ctx = av.CodecContext.create("libx264", "w")
    ctx.width, ctx.height, ctx.pix_fmt = 320, 240, "yuv420p"
    ctx.time_base = Fraction(1, fps)
    ctx.options = {"g": str(fps), "bf": "0", "tune": "zerolatency"}
    packets = []
    for i in range(count):
        img = np.full((240, 320, 3), (i * 5) % 256, dtype=np.uint8)
        frame = av.VideoFrame.from_ndarray(img, format="rgb24").reformat(format="yuv420p")
        frame.pts = i
        packets += ctx.encode(frame)
    packets += ctx.encode(None)
    return [(bytes(p), p.is_keyframe) for p in packets]


async def _agen(items):
    for i in items:
        yield i


async def _live_stream(serial, channel, main_stream=True, verification_code=None):
    units, pts = _h264_frames(), 0
    while True:
        for data, keyframe in units:
            yield Frame("h264", pts, data, keyframe)
            pts += 3600
            await asyncio.sleep(0.04)


class FakePush:
    """hikconnect.push.Push which is connected and delivers what a test sends."""

    def __init__(self, on_message, state=None, on_state=None):
        self.on_message = on_message
        self.connected = asyncio.Event()
        self.connected.set()

    async def run(self):
        """Returns at once, tests wait for background tasks."""


def _api():
    api = MagicMock()
    api.push = MagicMock(side_effect=FakePush)
    api.login = AsyncMock()
    api.is_refresh_login_needed.return_value = False
    api.get_devices = lambda: _agen([{
        "id": "DS-KV-1", "name": "Doorbell", "serial": "D1", "type": "DS-KV6113",
        "version": "V1", "locks": {1: 1}, "local_ip": None, "wan_ip": None,
        "is_online": True, "wifi_signal": None, "update_available": False, "is_encrypted": True, "talk": 1,
        "relays": 0, "is_intercom": False,
    }])
    api.get_cameras = lambda serial: _agen([
        {"id": "cam1", "name": "Entrance", "channel_number": 1, "signal_status": 1, "is_shown": 1},
        {"id": "cam2", "name": "Hidden", "channel_number": 2, "signal_status": 1, "is_shown": 0},
        # intercom channel without a lock, issue #54
        {"id": "cam3", "name": "Phantom", "channel_number": 3, "signal_status": 0, "is_shown": 1},
    ])
    api.get_areas = lambda serial: _agen([])
    api.get_call_status = AsyncMock(return_value={"status": "idle", "info": {}})
    api.get_snapshot = AsyncMock(return_value=JPEG)
    api.live_stream = MagicMock(side_effect=_live_stream)
    api.close = AsyncMock()
    return api


async def _setup(hass, api, **options):
    entry = MockConfigEntry(
        domain=DOMAIN, version=2,
        data={"username": "u", "password": "p", "base_url": "https://api.hik-connect.com"},
        options={"verification_code": "ABCDEF", **options},
    )
    entry.add_to_hass(hass)
    with patch("custom_components.hikconnect.HikConnect", return_value=api):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_camera(hass: HomeAssistant):
    api = _api()
    entry = await _setup(hass, api)
    # a camera of a skipped channel registered by a previous version is removed on reload
    registry = er.async_get(hass)
    stale = registry.async_get_or_create(
        "camera", DOMAIN, "hikconnect-DS-KV-1-cam3-camera", config_entry=entry
    )
    with patch("custom_components.hikconnect.HikConnect", return_value=api):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert registry.async_get(stale.entity_id) is None

    cameras = hass.states.async_entity_ids("camera")
    assert len(cameras) == 1

    image = await async_get_image(hass, cameras[0])
    assert image.content == JPEG
    api.get_snapshot.assert_awaited_once_with("D1", 1, is_encrypted=True, verification_code="ABCDEF")

    await async_get_image(hass, cameras[0])
    assert api.get_snapshot.await_count == 1, "second call within interval must be cached"

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert "verification_code" in [str(k) for k in result["data_schema"].schema]
    assert "call_status_scan_interval_seconds" in [
        str(k) for k in result["data_schema"].schema
    ]


async def _no_response(*args, **kwargs):
    await asyncio.sleep(3600)


@pytest.mark.parametrize("expected_lingering_timers", [True])  # HLS idle timer of HA stream
@pytest.mark.parametrize("snapshot_error", [SnapshotError("meta 2009"), _no_response])
async def test_snapshot_falls_back_to_stream(
    hass: HomeAssistant, hass_client_no_auth, snapshot_error, caplog
):
    """End to end: HA stream (PyAV) reads the view and decodes a JPEG."""
    api = _api()
    api.get_snapshot.side_effect = snapshot_error
    assert await async_setup_component(hass, "stream", {})
    entry = await _setup(hass, api)
    client = await hass_client_no_auth()
    await async_process_ha_core_config(
        hass, {"internal_url": str(client.make_url("/")).rstrip("/")}
    )
    entity_id = hass.states.async_entity_ids("camera")[0]
    camera = next(iter(hass.data[DOMAIN]["cameras"].values()))

    # within the time HA gives a still image, also when the capture never answers (issue #6)
    thumbnail = await async_get_image(hass, entity_id, width=80, height=60)
    assert "using live stream: " in caplog.text and "using live stream: \n" not in caplog.text
    assert _jpeg_width(thumbnail.content) == 80

    # the thumbnail scaled for the frontend must not be served as the full image
    image = await async_get_image(hass, entity_id)
    assert image.content != JPEG
    assert _jpeg_width(image.content) == 320
    assert api.get_snapshot.await_count == 1, "one capture for all sizes"

    # issue #91: the worker would retry the URL of the unloaded camera until HA restarts
    with patch.object(camera.stream, "stop", wraps=camera.stream.stop) as stop:
        assert await hass.config_entries.async_unload(entry.entry_id)
    stop.assert_awaited_once()


def _jpeg_width(data):
    with av.open(io.BytesIO(data)) as container:
        return container.streams.video[0].codec_context.width


async def test_verification_code_per_device(hass: HomeAssistant):
    api = _api()
    entry = await _setup(hass, api, verification_codes={"D1": "DEVICE"})
    entity_id = hass.states.async_entity_ids("camera")[0]
    await async_get_image(hass, entity_id)
    api.get_snapshot.assert_awaited_once_with("D1", 1, is_encrypted=True, verification_code="DEVICE")

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"scan_interval_minutes": 15, "indoor_station_scan_interval_seconds": 60},
    )
    assert result["step_id"] == "devices"
    assert "D1" in [str(k) for k in result["data_schema"].schema]
    with patch("custom_components.hikconnect.HikConnect", return_value=api):
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"D1": ""})
        await hass.async_block_till_done()
    assert result["data"]["verification_codes"] == {}
