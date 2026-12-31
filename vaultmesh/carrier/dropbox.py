from .webdav import RcloneRemote


class Dropbox(RcloneRemote):
    backend = "dropbox"
