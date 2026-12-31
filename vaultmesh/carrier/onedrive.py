from .webdav import RcloneRemote


class OneDrive(RcloneRemote):
    backend = "onedrive"
