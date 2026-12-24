from unittest.mock import MagicMock, patch

from photobooth.services import information
from photobooth.services.information import FILES_COUNT_INTERVAL, InformationService


def test_files_are_counted_once_per_interval(tmp_path):
    (tmp_path / "a.jpg").touch()
    folders = dict.fromkeys(("MEDIA_PATH", "CACHE_PATH", "TMP_PATH", "RECYCLE_PATH"), str(tmp_path))
    service = InformationService(MagicMock())

    with patch.multiple(information, **folders), patch.object(information.time, "monotonic") as clock:
        clock.return_value = 1000.0
        assert service._gather_files_count()["files_media"] == 1

        (tmp_path / "b.jpg").touch()
        clock.return_value += FILES_COUNT_INTERVAL - 1
        assert service._gather_files_count()["files_media"] == 1

        clock.return_value += 1
        assert service._gather_files_count()["files_media"] == 2
