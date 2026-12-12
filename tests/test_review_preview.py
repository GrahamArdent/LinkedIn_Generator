import json
from pathlib import Path
import subprocess
import sys

import pytest

from src.app.operational import Application
from src.app.operational_store import Store, sha


def test_cli_preview_is_version_bound_and_survives_reopen(tmp_path):
    store = Store.initialize(tmp_path / 'store')
    app = Application(store, None)
    app.save_idea('preview', 'Fixture for an isolated review')
    text = app.edit('preview', 'A draft with “exact” punctuation.\n\nSecond paragraph.', expected_brief=1, expected_text=None)
    command = [
        sys.executable, str(Path(__file__).resolve().parents[1] / 'scripts/linkedin_app.py'),
        '--data-root', str(store.root), 'review-preview', '--id', 'preview',
        '--expected-brief', '1', '--expected-text', str(text['version']),
    ]
    original = subprocess.check_output(command)
    assert subprocess.check_output(command) == original
    preview = json.loads(original)
    digest = preview.pop('preview_sha256')
    assert sha(preview) == digest
    assert preview['text'] == app.export('preview')['text']
    assert preview['text_sha256'] == text['content_sha256']
    assert preview['state'] == 'preview'
    assert preview['text_origin'] == 'manual'
    assert preview['preparation_sources'] == []
    assert preview['visual_asset'] is preview['destination'] is preview['scheduled_at'] is None
    assert preview['publication_enabled'] is preview['publication_approved'] is False

    app.save_idea('preview', 'An updated brief', expected_brief=1)
    rejected = subprocess.run(command, capture_output=True, check=False)
    assert rejected.returncode == 2
    assert json.loads(rejected.stderr)['error_code'] == 'STALE_WRITING_VERSION'
    with pytest.raises(ValueError, match='STALE_WRITING_VERSION'):
        app.review_preview('preview', expected_brief=2, expected_text=text['version'])


def test_only_generated_version_carries_its_preparation_sources(tmp_path):
    store = Store.initialize(tmp_path / 'store')
    app = Application(store, None)
    app.save_idea('preview', 'Fixture', urls=['https://example.org/unverified'])
    store.admit('attempt', {}, {})
    store.reserve('attempt', 'preparation', {})
    store.commit_stage('attempt', 'preparation', {'request': {'evidence': [
        {'title': 'Source used in preparation', 'url': 'https://example.org/source', 'fact': 'Omitted'},
        {'title': 'Private testimony', 'fact': 'Omitted'},
    ]}})
    generated = store.save_text('preview', 'Generated draft', 1, None, attempt='attempt', stage='draft')
    preview = app.review_preview('preview', expected_brief=1, expected_text=generated['version'])
    assert preview['preparation_sources'] == [
        {'title': 'Source used in preparation', 'url': 'https://example.org/source'},
    ]
    edited = app.edit('preview', 'A different claim', expected_brief=1, expected_text=generated['version'])
    new_preview = app.review_preview('preview', expected_brief=1, expected_text=edited['version'])
    assert new_preview['parent_text_version'] == generated['version']
    assert new_preview['preparation_sources'] == []
    assert new_preview['preview_sha256'] != preview['preview_sha256']
    with pytest.raises(ValueError, match='STALE_WRITING_VERSION'):
        app.review_preview('preview', expected_brief=1, expected_text=generated['version'])
