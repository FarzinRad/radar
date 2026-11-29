import base64
import json

import pytest

from radar import ig_web, notify


def test_corrupt_session_never_echoes_credential(monkeypatch):
    monkeypatch.setenv('IG_SESSION', 'secret-not-base64')
    with pytest.raises(ig_web.PublishError, match='IG_SESSION نامعتبر') as error:
        ig_web._session()
    assert 'secret-not-base64' not in str(error.value)


def test_session_accepts_only_instagram_cookies(monkeypatch):
    cookies = [{'name': 'sessionid', 'value': 'secret', 'domain': '.instagram.com'},
               {'name': 'unrelated', 'value': 'private', 'domain': 'notinstagram.com'}]
    monkeypatch.setenv('IG_SESSION', base64.b64encode(json.dumps({'cookies': cookies}).encode()).decode())
    assert ig_web._session() == {'cookies': cookies[:1], 'origins': []}


def test_media_preflight_and_caption_length(tmp_path):
    video = tmp_path / 'card.mp4'
    video.write_bytes(b'media')
    ig_web._validate([str(video)], 'کپشن')
    with pytest.raises(ig_web.PublishError, match='۲۲۰۰'):
        ig_web._validate([str(video)], 'x' * 2201)
    with pytest.raises(ig_web.PublishError, match='وجود ندارد'):
        ig_web._validate([str(tmp_path / 'missing.mp4')], '')


def test_kind_filter_applies_before_merge_without_mutating_telegram(monkeypatch):
    rep = {'kind': 'report', 'png': 'r.png', 'text': 'گزارش'}
    alb = {'kind': 'album', 'album_media': [{'png': 'a.png'}], 'text': 'شهرها'}
    for kinds, expected in [('report', ['r.png']), ('album', ['a.png']), ('report,album', ['r.png', 'a.png'])]:
        monkeypatch.setenv('IG_WEB_KINDS', kinds)
        payloads = notify.instagram_payloads([rep, alb])
        assert [n for a in payloads if not a.get('ig_merged') for n in notify.ig_slides(a)] == expected
    assert 'ig_lead' not in alb and 'ig_merged' not in rep


def test_partial_render_is_not_published_as_success(monkeypatch):
    monkeypatch.setenv('IG_WEB_KINDS', 'report,album')
    with pytest.raises(ValueError, match='کامل'):
        notify.instagram_payloads([{'kind': 'report', 'png': 'r.png'}, {'kind': 'album', 'media': True}])


def test_instagram_failure_returns_nonzero_after_other_channels(monkeypatch):
    items = [{'kind': 'report', 'png': 'r.png', 'text': 'وضعیت'}]
    sent = []

    def telegram(a):
        sent.append('telegram')

    def instagram(a):
        sent.append('instagram')
        return False

    monkeypatch.setattr(notify, 'CHANNELS', [instagram, telegram])
    monkeypatch.setattr(notify.cfg, 'load_json', lambda *a, **k: items)
    assert notify.main([]) == 1
    assert sent == ['instagram', 'telegram']


def test_only_instagram_does_not_resend_telegram(monkeypatch):
    sent = []

    def telegram(a):
        pytest.fail('Telegram must not be called')

    def instagram(a):
        sent.append(a)
        return True

    monkeypatch.setattr(notify, 'CHANNELS', [instagram, telegram])
    monkeypatch.setattr(notify.cfg, 'load_json', lambda *a, **k: [{'kind': 'report', 'png': 'r.png', 'text': 'وضعیت'}])
    assert notify.main(['--only', 'instagram']) == 0
    assert len(sent) == 1


def test_web_mode_ignores_old_meta_token(monkeypatch):
    monkeypatch.setenv('IG_PUBLISHER', 'web')
    monkeypatch.setenv('IG_USER_ID', 'old-id')
    monkeypatch.setenv('IG_ACCESS_TOKEN', 'old-token')
    monkeypatch.setattr(notify, 'instagram_web', lambda a: 'web')
    assert notify.instagram({}) == 'web'


def test_preview_requires_a_real_report_or_album(monkeypatch):
    monkeypatch.setattr(notify.cfg, 'load_json', lambda *a, **k: [{'kind': 'up', 'test': True}])
    assert notify.main(['--only', 'instagram', '--require-instagram']) == 1


def test_private_alerts_never_go_to_public_channels(monkeypatch):
    def x_post(a):
        pytest.fail('Private alert must not be sent to X')

    monkeypatch.setattr(notify, 'CHANNELS', [x_post])
    monkeypatch.setattr(notify.cfg, 'load_json', lambda *a, **k: [{'private': True, 'kind': 'up'}])
    assert notify.main(['--private', '--only', 'x']) == 0


@pytest.mark.parametrize('raw,expected', [(None, 10), ('1', 1), ('5', 5), ('10', 10), ('20', 20)])
def test_web_slide_limit_counts_country_and_keeps_order(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv('IG_WEB_MAX_SLIDES', raising=False)
    else:
        monkeypatch.setenv('IG_WEB_MAX_SLIDES', raw)
    a = {'ig_lead': {'mp4': 'country.mp4'},
         'album_media': [{'mp4': f'city-{i}.mp4'} for i in range(25)]}
    before = json.dumps(a)
    slides = notify.ig_slides(a)
    assert slides == (['country.mp4'] + [f'city-{i}.mp4' for i in range(25)])[:expected]
    assert json.dumps(a) == before


@pytest.mark.parametrize('raw', ['0', '-1', '21', 'abc', '10.5'])
def test_invalid_slide_limit_fails_before_browser(monkeypatch, raw, tmp_path):
    monkeypatch.setenv('IG_WEB_MAX_SLIDES', raw)
    video = tmp_path / 'test.mp4'
    video.write_bytes(b'video')
    monkeypatch.setattr(ig_web, '_logged_in', lambda page: pytest.fail('Browser must not be used'))
    with pytest.raises(ig_web.PublishError, match='IG_WEB_MAX_SLIDES'):
        ig_web.publish(None, [str(video)], 'کپشن', dry_run=True)


@pytest.mark.parametrize('limit,count,allowed', [('10', 10, True), ('10', 11, False), ('20', 20, True), ('20', 21, False)])
def test_upload_preflight_uses_same_slide_limit(monkeypatch, tmp_path, limit, count, allowed):
    monkeypatch.setenv('IG_WEB_MAX_SLIDES', limit)
    paths = []
    for i in range(count):
        p = tmp_path / f'c-{i}.mp4'
        p.write_bytes(b'video')
        paths.append(str(p))
    if allowed:
        ig_web._validate(paths, 'کپشن')
    else:
        with pytest.raises(ig_web.PublishError, match='IG_WEB_MAX_SLIDES'):
            ig_web._validate(paths, 'کپشن')


def test_legacy_api_limit_can_stay_at_ten(monkeypatch):
    monkeypatch.setenv('IG_WEB_MAX_SLIDES', '20')
    a = {'album_media': [{'png': f'{i}.png'} for i in range(25)]}
    assert len(notify.ig_slides(a)) == 20
    assert len(notify.ig_slides(a, limit=10)) == 10
