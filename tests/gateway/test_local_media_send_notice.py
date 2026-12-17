"""Verification test for t_610d5c77: LocalSessionAdapter.send_document/_video/_voice/_image_file
must publish a real on-disk-path notice into the event stream, not silently drop (the
BasePlatformAdapter fallback notice used to route through self.send(), a deliberate no-op here).
"""
import pytest

from tests.gateway.test_session_end_delegations import _local


def _notices(frames):
    return [f['params']['payload'] for f in frames if f['params']['type'] == 'notification.show']


@pytest.mark.asyncio
async def test_send_document_on_local_publishes_a_real_path_notice(tmp_path, monkeypatch):
    runner, authority, ref, _actor = await _local(tmp_path, monkeypatch)
    live = authority.sessions[ref.session_id]
    adapter = runner._delivery_adapter_for(live.source)
    frames = []
    live.event_stream.observers.add(frames.append)

    doc_path = tmp_path / 'business-plan.docx'
    doc_path.write_bytes(b'fake docx bytes')

    result = await adapter.send_document(live.source.chat_id, str(doc_path), file_name='business-plan.docx')

    assert result.success, 'send_document must report success once the notice really reached a viewer'
    [notice] = _notices(frames)
    assert 'business-plan.docx' in notice['text']
    assert str(doc_path) in notice['text'], 'the real on-disk path must be in the notice (nothing to transport locally)'


@pytest.mark.asyncio
async def test_send_document_with_no_live_session_reports_failure_not_silent_success(tmp_path, monkeypatch):
    runner, authority, ref, _actor = await _local(tmp_path, monkeypatch)
    live = authority.sessions[ref.session_id]
    adapter = runner._delivery_adapter_for(live.source)
    result = await adapter.send_document('no-such-chat', str(tmp_path / 'ghost.docx'), file_name='ghost.docx')
    assert result.success is False
    assert result.error


@pytest.mark.asyncio
@pytest.mark.parametrize('method,kwarg,kind_word', [
    ('send_video', 'video_path', 'Video'),
    ('send_voice', 'audio_path', 'Voice message'),
    ('send_image_file', 'image_path', 'Image'),
])
async def test_other_media_overrides_also_publish_real_notices(tmp_path, monkeypatch, method, kwarg, kind_word):
    runner, authority, ref, _actor = await _local(tmp_path, monkeypatch)
    live = authority.sessions[ref.session_id]
    adapter = runner._delivery_adapter_for(live.source)
    frames = []
    live.event_stream.observers.add(frames.append)

    media_path = tmp_path / 'clip.bin'
    media_path.write_bytes(b'x')

    result = await getattr(adapter, method)(live.source.chat_id, **{kwarg: str(media_path)})

    assert result.success
    [notice] = _notices(frames)
    assert kind_word in notice['text']
    assert str(media_path) in notice['text']
