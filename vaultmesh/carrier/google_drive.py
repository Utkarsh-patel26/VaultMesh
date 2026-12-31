from .webdav import RcloneRemote


class GoogleDrive(RcloneRemote):
    backend = "drive"
