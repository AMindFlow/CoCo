class DeliveryError(ValueError):
    def __init__(self, code, message, *, details=None):
        super().__init__(message)
        self.code = code
        self.details = details or {}

    def as_dict(self):
        return {"code": self.code, "message": str(self), "details": self.details}


def require(condition, code, message):
    if not condition:
        raise DeliveryError(code, message)
