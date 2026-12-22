import typing

from loguru import logger
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.serializers import Serializer


class SerializerMixin:
    serializer_class: typing.Optional[typing.Type[Serializer]] = None

    def get_serializer_class(self) -> typing.Type[Serializer]:
        if self.serializer_class is None:
            raise ValidationError("serializer_class must not be None")
        return self.serializer_class

    def deserialize(self, data={}) -> Serializer:
        serializer_cls = self.get_serializer_class()
        return serializer_cls(data=data)


class CreateMixin(SerializerMixin):
    def perform_create(self, request, serializer: Serializer) -> Response:
        raise NotImplementedError("Subclasses must implement perform_create()")

    def create(self, request) -> Response:
        try:
            request_serializer = self.deserialize(data=request.data)
            request_serializer.is_valid(raise_exception=True)
            return self.perform_create(request, request_serializer)
        except Exception as e:
            logger.opt(exception=True).error(f"Error during request serialization: {e}")
            raise e
