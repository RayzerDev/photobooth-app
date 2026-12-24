from collections.abc import Generator
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageChops

from photobooth.appconfig import appconfig
from photobooth.container import container
from photobooth.database.models import Mediaitem

INKWELL = "FilterPilgram2.inkwell"


def _colorfulness(path: Path) -> int:
    """largest difference between the color channels, a few units at most for a black and white jpeg"""
    with Image.open(path) as image:
        return max(max(pixel) - min(pixel) for pixel in image.convert("RGB").resize((60, 40)).get_flattened_data())


@pytest.fixture
def collage(client: TestClient) -> Generator[Mediaitem]:
    config = appconfig.actions.collage[0].processing
    config.canvas_img_background_enable = config.canvas_img_front_enable = config.canvas_elements_enable = False
    config.canvas_fill_background_enable = False
    assert client.get("/actions/collage/0").is_success
    container.processing_service.wait_until_job_finished()
    item = container.mediacollection_service.get_item_latest()
    yield item

    # the database is shared with the other tests, which pick the latest item
    for job_item in container.mediacollection_service.get_items_relto_job(item.job_identifier):
        container.mediacollection_service.delete_item(job_item)


def _poses(collage: Mediaitem) -> list[Mediaitem]:
    return [i for i in container.mediacollection_service.get_items_relto_job(collage.job_identifier) if i.media_type == "image"]


def _reload(item_id: UUID) -> Mediaitem:
    return container.mediacollection_service.get_item(item_id)


def test_collage_is_filtered_then_gets_its_colors_back(client: TestClient, collage: Mediaitem):
    poses_before = [p.processed.read_bytes() for p in _poses(collage)]
    with Image.open(collage.processed) as image:
        before = image.convert("RGB")
    predefined = [d["image_filter"] for d in collage.pipeline_config["merge_definition"] if d["predefined_image"]]

    assert client.patch(f"/filter/{collage.id}?filter={INKWELL}").is_success

    filtered = _reload(collage.id)
    assert filtered.processed == collage.processed
    assert filtered.revision > collage.revision
    definitions = filtered.pipeline_config["merge_definition"]
    assert {d["image_filter"] for d in definitions if not d["predefined_image"]} == {INKWELL}
    assert [d["image_filter"] for d in definitions if d["predefined_image"]] == predefined
    assert [p.processed.read_bytes() for p in _poses(collage)] == poses_before
    if not predefined:
        assert _colorfulness(filtered.processed) < 12

    assert client.patch(f"/filter/{collage.id}?filter=original").is_success
    with Image.open(collage.processed) as image:
        difference = ImageChops.difference(before, image.convert("RGB")).convert("L").resize((60, 40))
    assert max(difference.get_flattened_data()) < 12


def test_refused_filter_leaves_the_collage_as_it_was(client: TestClient, collage: Mediaitem):
    before = collage.processed.read_bytes()
    assert client.patch(f"/filter/{collage.id}?filter=FilterPilgram2.nope").status_code == 406

    container.mediacollection_service.delete_item(_poses(collage)[0])
    assert client.patch(f"/filter/{collage.id}?filter={INKWELL}").status_code == 406
    assert collage.processed.read_bytes() == before
    assert _reload(collage.id).revision == collage.revision
