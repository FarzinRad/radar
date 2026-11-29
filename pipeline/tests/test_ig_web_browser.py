"""Regression tests using a real browser against a local Instagram UI fixture.
Run with IG_BROWSER_TESTS=1; no network, account or external publication.
"""
import os

import pytest

from radar import ig_web

pytestmark = pytest.mark.skipif(os.environ.get('IG_BROWSER_TESTS') != '1', reason='opt-in browser tests')


@pytest.fixture
def page(monkeypatch):
    from playwright.sync_api import sync_playwright
    monkeypatch.setattr(ig_web, '_logged_in', lambda page: True)
    with sync_playwright() as pw:
        browser = ig_web._launch(pw, True)
        page = browser.new_page()
        yield page
        browser.close()


def fixture(page, post_role='button', steps=2, chooser=False, busy_ms=0):
    page.set_content('''
        <button style="display:none"><svg aria-label="Create"></svg></button>
        <button id="create">Create</button><main id="main"></main>
        <script>
        window.shared=0; window.uploaded=[];
        create.onclick=()=> main.innerHTML='<div role="POST_ROLE" id="post">Post</div>';
        document.addEventListener('click', e=> {
          if(e.target.id==='post') {
            main.innerHTML='UPLOAD';
            const upload=()=> {
              window.uploaded=Array.from(document.querySelector('input[type=file]').files).map(f=>f.name);
              if (BUSY_MS) {
                const busy=document.createElement('div'); busy.id='busy';
                busy.style='position:fixed;inset:0;z-index:99999;background:#fff8';
                document.body.appendChild(busy); setTimeout(()=>busy.remove(), BUSY_MS);
              }
              window.step=0; next();
            };
            const next=()=> {
              if(window.step++ < STEPS) {
                main.innerHTML='<button id="next">Next</button>';
                document.querySelector('#next').onclick=next;
              } else {
                main.innerHTML='<div contenteditable="true" role="textbox"></div><button id="share">Share</button>';
                document.querySelector('#share').onclick=()=> {window.shared++; main.innerHTML='<h2>Your post has been shared.</h2>';};
              }
            };
            CHOOSER
          }
        });
        </script>
    '''.replace('POST_ROLE', post_role).replace('STEPS', str(steps)).replace('BUSY_MS', str(busy_ms)).replace('UPLOAD',
        '<button id="select">Select from computer</button>' if chooser else
        '<form><input style="display:none" type="file" accept="image/png,video/mp4" multiple></form>').replace('CHOOSER',
        '''document.querySelector('#select').onclick=()=> {
            let input=document.createElement('input'); input.type='file'; input.multiple=true;
            input.accept='image/png,video/mp4'; input.onchange=upload; document.body.appendChild(input); input.click();
        };''' if chooser else "document.querySelector('input[type=file]').onchange=upload;"))


@pytest.mark.parametrize('role,steps,chooser', [('button', 2, False), ('link', 1, False), ('menuitem', 2, True)])
def test_preview_uploads_hidden_or_dynamic_input_but_never_shares(page, tmp_path, role, steps, chooser):
    fixture(page, role, steps, chooser)
    media = tmp_path / 'weather.mp4'
    media.write_bytes(b'fixture')
    ig_web.publish(page, [str(media)], 'وضعیت هوا', dry_run=True)
    assert page.evaluate('window.shared') == 0
    assert page.evaluate('window.uploaded') == ['weather.mp4']
    assert page.get_by_role('textbox').inner_text() == 'وضعیت هوا'


def test_share_is_confirmed_once_in_local_fixture(page, tmp_path):
    fixture(page)
    media = tmp_path / 'weather.png'
    media.write_bytes(b'fixture')
    ig_web.publish(page, [str(media)], 'وضعیت هوا')
    assert page.evaluate('window.shared') == 1
    assert page.get_by_text('Your post has been shared.', exact=True).is_visible()


@pytest.mark.parametrize('active,valid', [('elnino_iran', True), ('someone_else', False)])
def test_account_guard_rejects_wrong_logged_in_account(page, monkeypatch, active, valid):
    monkeypatch.setenv('IG_USERNAME', 'elnino_iran')
    markup = '<a href="/accounts/edit/">Edit profile</a>' if valid else '<button>Follow</button>'
    page.route('https://www.instagram.com/**', lambda route: route.fulfill(body=markup))
    if valid:
        ig_web._verify_account(page)
    else:
        with pytest.raises(ig_web.PublishError, match='IG_USERNAME'):
            ig_web._verify_account(page)


@pytest.mark.parametrize('count', [10, 20])
def test_full_carousel_preview_preserves_all_files_without_share(page, monkeypatch, tmp_path, count):
    monkeypatch.setenv('IG_WEB_MAX_SLIDES', str(count))
    fixture(page)
    paths = []
    for i in range(count):
        p = tmp_path / f'weather-{i:02d}.mp4'
        p.write_bytes(b'video fixture')
        paths.append(str(p))
    ig_web.publish(page, paths, 'گزارش کشور و شهرها', dry_run=True)
    assert page.evaluate('window.uploaded') == [f'weather-{i:02d}.mp4' for i in range(count)]
    assert page.evaluate('window.shared') == 0
    assert page.get_by_role('textbox').inner_text() == 'گزارش کشور و شهرها'


def test_twenty_video_preview_waits_through_processing_overlay(page, monkeypatch, tmp_path):
    monkeypatch.setenv('IG_WEB_MAX_SLIDES', '20')
    fixture(page, busy_ms=16000)
    paths = []
    for i in range(20):
        p = tmp_path / f'weather-{i}.mp4'
        p.write_bytes(b'video fixture')
        paths.append(str(p))
    ig_web.publish(page, paths, 'گزارش', dry_run=True)
    assert page.evaluate('window.uploaded.length') == 20
    assert page.evaluate('window.shared') == 0
    assert page.get_by_role('textbox').inner_text() == 'گزارش'
