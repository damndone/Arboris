"""A document replaced while it is being opened is read in its new version; anything unsafe is still refused.

Every step of an Agent turn publishes the session's metadata by replacing the file. A reader that opened the old
file just before the replacement was told the conversation did not exist, and a command-line turn was aborted.
"""
import json
import os

import pytest

from workbench import jsonl_store
from workbench.http import agent_turn_routes as routes
from workbench.jsonl_store import JournalChangedError, journal_file, read_identified_document, replace_document
from workbench.projects import create_project
from workbench.repository.session_events import AgentEventStream
from workbench.repository.sessions import JsonlSessionRepository


def publish(path, value):
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        replace_document(folder, path.name, json.dumps(value).encode())
    finally:
        os.close(folder)


@pytest.fixture
def replaced_after_open(monkeypatch):
    """Replace the named file right after each of its first ``times`` openings, before the reader checks it."""
    real = os.open

    def arrange(path, times, new):
        seen = {'opened': 0}

        def opening(name, flags, *args, **kwargs):
            fd = real(name, flags, *args, **kwargs)
            if name == path.name and seen['opened'] < times:
                seen['opened'] += 1
                publish(path, new)
            return fd
        monkeypatch.setattr(jsonl_store.os, 'open', opening)
        return seen
    return arrange


@pytest.fixture
def note(tmp_path):
    path = tmp_path / 'notes' / 'tide.meta.json'
    path.parent.mkdir()
    publish(path, {'note_id': 'tide', 'version': 1})
    return path


@pytest.mark.parametrize('times', [1, 3])
def test_a_replaced_document_is_read_in_its_new_version(note, replaced_after_open, times):
    seen = replaced_after_open(note, times, {'note_id': 'tide', 'version': 2})
    assert read_identified_document(note, 'note_id', 'tide')['version'] == 2 and seen['opened'] == times


def test_a_document_that_never_settles_is_refused(note, replaced_after_open):
    replaced_after_open(note, jsonl_store.REOPEN_LIMIT, {'note_id': 'tide', 'version': 2})
    with pytest.raises(JournalChangedError, match='kept changing'):
        read_identified_document(note, 'note_id', 'tide')


def test_a_removed_document_is_absent(note, monkeypatch):
    real = os.open

    def opening(name, flags, *args, **kwargs):
        fd = real(name, flags, *args, **kwargs)
        if name == note.name:
            note.unlink()
        return fd
    monkeypatch.setattr(jsonl_store.os, 'open', opening)
    with pytest.raises(FileNotFoundError):
        read_identified_document(note, 'note_id', 'tide')


def test_shared_and_linked_files_are_still_refused(note):
    twin = note.with_name('twin.json')
    os.link(note, twin)
    descriptors = len(os.listdir('/dev/fd'))
    with pytest.raises(ValueError, match='private regular file'), journal_file(note):
        pass
    twin.unlink()
    twin.symlink_to(note)
    with pytest.raises(OSError), journal_file(twin):
        pass
    assert len(os.listdir('/dev/fd')) == descriptors


def test_polling_a_turn_survives_a_metadata_update(tmp_path, replaced_after_open):
    root = create_project(tmp_path, 'tide').root
    repository, events = JsonlSessionRepository(root / 'workbench'), AgentEventStream(root / 'workbench')
    repository.create_session('s1', chain_id='run:x', role='chain')
    events.emit('s1', 'turn_start', {})
    metadata = repository._metadata_path('s1')
    seen = replaced_after_open(metadata, 1, {**json.loads(metadata.read_text()), 'execution_mode': 'auto'})
    polled = routes.get_agent_events('s1', str(root), after_seq=0)
    assert seen['opened'] == 1 and [event['event_type'] for event in polled['events']] == ['turn_start']
