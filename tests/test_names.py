"""What was stored before the app was renamed still counts."""

from vaultmesh.carrier import FOLDER_MARK, HOLD_MARK, is_hold


def test_the_main_channel_is_found_under_any_name():
    assert is_hold("Files stored here. " + HOLD_MARK) and is_hold("Deleting messages here deletes files. #earlier-hold")
    assert not is_hold("") and not is_hold(FOLDER_MARK) and not is_hold("my holdings #hold")


async def test_an_earlier_file_list_is_read(boat):
    old, new = await boat("old"), await boat("new")
    old.manifest.mkdir("/Kept")
    for data in (old.manifest.export(), old.manifest.export() | {"format": "earlier-manifest"}):
        assert data["format"] in ("vaultmesh-manifest", "earlier-manifest")
        new.manifest.merge(data)
        assert new.manifest.find("/Kept")
