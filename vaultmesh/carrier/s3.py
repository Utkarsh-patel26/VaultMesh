from .webdav import RcloneRemote


class S3(RcloneRemote):
    backend = "s3"
