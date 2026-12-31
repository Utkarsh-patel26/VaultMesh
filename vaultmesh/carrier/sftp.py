from .webdav import RcloneRemote


class SFTP(RcloneRemote):
    backend = "sftp"
