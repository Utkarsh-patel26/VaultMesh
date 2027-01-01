"""A new user signs in and the drive is there, without looking for a setting."""

import pytest

from vaultmesh import drive as D
from vaultmesh import tools


@pytest.fixture
async def pc(boat, monkeypatch):
    """A Windows computer without the driver. Nothing real is installed or mounted."""
    e = await boat()
    e.config.update(auto_mount=True)
    e.pc = {"driver": False, "asked": 0, "allow": True, "mounted": 0}

    async def install():
        e.pc["asked"] += 1
        if not e.pc["allow"]:
            raise OSError("WinFsp was not installed.")
        e.pc["driver"] = True

    async def mount():
        e.pc["mounted"] += 1
    monkeypatch.setattr(D, "WINDOWS", True)
    monkeypatch.setattr(tools, "winfsp_installed", lambda: e.pc["driver"])
    monkeypatch.setattr(tools, "install_winfsp", install)
    monkeypatch.setattr(e.drive, "mount", mount)
    return e


async def test_the_drive_sets_itself_up(pc):
    assert pc.config["label"] == "Personal Storage" and pc.config["letter"] == "S" and pc.config["write_mode"] == "direct"
    await pc.drive.set_up()
    assert pc.pc == {"driver": True, "asked": 1, "allow": True, "mounted": 1} and not pc.drive.busy
    await pc.drive.tend()
    assert pc.pc["mounted"] == 1  # unmounting it by hand later must last


async def test_saying_no_is_asked_once_and_the_button_still_works(pc):
    pc.pc["allow"] = False
    with pytest.raises(OSError):
        await pc.drive.set_up()
    await pc.drive.set_up()  # the next start
    assert pc.pc["asked"] == 1 and not pc.pc["mounted"] and not pc.drive.busy
    pc.pc["allow"] = True
    await pc.drive.get_driver()
    assert pc.pc["mounted"] == 1


async def test_a_driver_installed_by_hand_is_noticed(pc):
    pc.config.update(driver_asked=True)
    await pc.drive.set_up()
    await pc.drive.tend()
    assert not pc.pc["mounted"]
    pc.pc["driver"] = True
    await pc.drive.tend()
    assert pc.pc["mounted"] == 1


async def test_nobody_gets_a_drive_they_declined(pc):
    pc.config.update(driver_asked=True)
    await pc.drive.set_up()
    pc.config.update(auto_mount=False)
    pc.pc["driver"] = True
    await pc.drive.tend()
    assert not pc.pc["mounted"]
