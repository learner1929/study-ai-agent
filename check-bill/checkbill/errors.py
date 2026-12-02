"""类型化异常体系: 禁止抛裸 Exception, 所有错误带错误码。"""


class AppError(Exception):
    """业务异常基类。"""

    def __init__(self, message: str, code: str = "APP_ERROR", status_code: int = 500):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


class ConfigError(AppError):
    """配置缺失或非法。"""

    def __init__(self, message: str):
        super().__init__(message, code="CONFIG_ERROR")


class NotFoundError(AppError):
    """资源不存在。"""

    def __init__(self, resource: str, ident: object):
        super().__init__(f"{resource} 不存在: {ident}", code="NOT_FOUND", status_code=404)


class BillValidationError(AppError):
    """对账文件校验失败(MD5/汇总三项不一致)。"""

    def __init__(self, message: str):
        super().__init__(message, code="BILL_VALIDATION_ERROR", status_code=422)


class DatabaseUnavailableError(AppError):
    """数据库连接失败。"""

    def __init__(self, message: str):
        super().__init__(message, code="DB_UNAVAILABLE", status_code=503)
