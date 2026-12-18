from rest_framework.test import APIClient


class CatalogueClient(APIClient):
    def __init__(self):
        super().__init__(HTTP_X_KPOPWINS_INTERNAL_KEY="test-internal")
