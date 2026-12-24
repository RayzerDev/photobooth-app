import logging
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy.orm.attributes import flag_modified

from photobooth.database.models import Mediaitem
from photobooth.services.collection import MediacollectionService
from photobooth.services.sse.sse_ import SseEventDbRemove
from tests.tests.util import dummy_mediaitem

logger = logging.getLogger(name=None)


@pytest.fixture()
def cs():
    # setup
    cs = MediacollectionService()

    yield cs


def test_start_maintain(cs: MediacollectionService):
    with patch.object(cs, "on_start_maintain") as mock:
        cs.start()

        mock.assert_called()


def test_start_stop(cs: MediacollectionService):
    cs.start()
    cs.stop()
    cs.stop()


def test_maintain(cs: MediacollectionService):
    cs.on_start_maintain()


def test_add_item(cs: MediacollectionService):
    count_before = cs.count()

    cs.add_item(dummy_mediaitem())

    assert count_before + 1 == cs.count()


def test_add_item_filedoesntexist(cs: MediacollectionService):
    count_before = cs.count()

    with pytest.raises(FileNotFoundError):
        cs.add_item(
            Mediaitem(
                job_identifier=uuid4(),
                media_type="image",
                processed=Path("./src/tests/assets/input_nonexistant.jpg"),
                pipeline_config={},
                show_in_gallery=True,
            )
        )

    assert count_before == cs.count()


def test_update_item_increments_revision(cs: MediacollectionService):
    dummy_item = dummy_mediaitem()
    cs.add_item(dummy_item)
    revision_before_update = dummy_item.revision

    # "simulate" a change, so the item is updated actually in the db.
    flag_modified(dummy_item, "pipeline_config")

    cs.update_item(dummy_item)

    assert dummy_item.revision > revision_before_update


def test_update_item_nochange_not_increment_revision(cs: MediacollectionService):
    dummy_item = dummy_mediaitem()
    cs.add_item(dummy_item)
    revision_before_update = dummy_item.revision

    cs.update_item(dummy_item)

    assert dummy_item.revision == revision_before_update


def test_delete_item(cs: MediacollectionService):
    dummy_item = dummy_mediaitem()
    cs.add_item(dummy_item)
    count_before = cs.count()

    cs.delete_item(dummy_item)

    assert count_before - 1 == cs.count()


def _job_item(job, media_type: str) -> Mediaitem:
    item = dummy_mediaitem()
    item.job_identifier = job
    item.media_type = media_type
    return item


def test_delete_collage_deletes_its_poses(cs: MediacollectionService):
    job = uuid4()
    poses = [_job_item(job, "image") for _ in range(3)]
    collage = _job_item(job, "collage")
    for item in [*poses, collage]:
        cs.add_item(item)

    cs.delete_item(collage)

    assert cs.db.list_job_items(job) == []


def test_delete_collage_keeps_poses_while_animation_remains(cs: MediacollectionService):
    job = uuid4()
    pose, collage, animation = _job_item(job, "image"), _job_item(job, "collage"), _job_item(job, "animation")
    for item in (pose, collage, animation):
        cs.add_item(item)

    cs.delete_item(collage)

    assert {i.id for i in cs.db.list_job_items(job)} == {pose.id, animation.id}


def test_delete_pose_keeps_collage(cs: MediacollectionService):
    job = uuid4()
    pose, collage = _job_item(job, "image"), _job_item(job, "collage")
    cs.add_item(pose)
    cs.add_item(collage)

    cs.delete_item(pose)

    assert [i.id for i in cs.db.list_job_items(job)] == [collage.id]


def test_delete_item_with_missing_original(cs: MediacollectionService, tmp_path: Path):
    item = dummy_mediaitem()
    item.captured_original = tmp_path / "original.jpg"
    item.captured_original.touch()
    cs.add_item(item)
    item.captured_original.unlink()

    with patch("photobooth.services.collection.sse_service.dispatch_event") as dispatch:
        cs.delete_item(item)

    assert not item.processed.exists()
    # the screens are told to remove the photo (log lines are dispatched too)
    assert [type(call.args[0]) for call in dispatch.call_args_list].count(SseEventDbRemove) == 1
