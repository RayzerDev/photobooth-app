import os
from pathlib import Path
from tempfile import TemporaryDirectory

from ... import TMP_PATH
from ...database.models import Mediaitem
from ..config.groups.actions import CollageProcessing, SingleImageProcessing
from ..config.models.models import PluginFilters
from .processes import process_and_generate_collage, process_image_inner


def apply_filter_to_collage(mediaitem: Mediaitem, job_items: list[Mediaitem], image_filter: str) -> None:
    """
    Parameters
    mediaitem: the collage.
    job_items: all items of its job, newest first.
    image_filter: "Plugin.filter", or "original" to get the colors back.

    What it does
    LK: assembles the collage again from its poses with the filter. Only the photos are filtered: the frame and predefined
    images keep their colors, and the pose files are not changed, so another filter always starts from the real photos.
    The file is replaced at once: a print or an upload never reads a half-written one.

    Output
    None, mediaitem.pipeline_config holds the filter (to be saved by the caller). Raises ValueError for an unknown filter or
    when a pose was deleted.
    """
    plugin_filter = PluginFilters(image_filter)
    config = CollageProcessing.model_validate(mediaitem.pipeline_config)
    slots = [definition for definition in config.merge_definition if not definition.predefined_image]
    poses = [item.processed for item in reversed(job_items) if item.media_type == "image"]
    if len(poses) != len(slots):
        raise ValueError(f"the collage needs {len(slots)} poses, {len(poses)} left")

    for slot in slots:
        slot.image_filter = plugin_filter
    pipeline_config = config.model_dump(mode="json")

    with TemporaryDirectory(dir=TMP_PATH) as folder:
        filtered: list[Path] = []
        for index, pose in enumerate(poses):
            filtered.append(Path(folder, f"{index}.png"))
            process_image_inner(pose, SingleImageProcessing(image_filter=plugin_filter), preview=False).save(filtered[-1], compress_level=1)

        result = Path(folder, mediaitem.processed.name)
        process_and_generate_collage(filtered, Mediaitem(processed=result, pipeline_config=pipeline_config))
        os.replace(result, mediaitem.processed)

    mediaitem.pipeline_config = pipeline_config
