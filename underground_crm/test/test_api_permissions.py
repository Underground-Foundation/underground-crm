from django.contrib.auth.models import Permission
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from underground_crm.models import (
    Address,
    Donation,
    Engagement,
    Interaction,
    Person,
    PersonNote,
    Tag,
)


class APIPermissionsTestCase(APITestCase):

    def setUp(self) -> None:
        # Create users
        self.public_user = Person.objects.create_user(
            email="public@example.com",
            password="publicpassword",
            is_staff=False,
            is_admin=False,
        )
        self.staff_user = Person.objects.create_user(
            email="staff@example.com",
            password="staffpassword",
            is_staff=True,
            is_admin=False,
        )
        # Endpoints to test
        self.models_by_endpoint = {
            "tag-list": Tag,
            "note-list": PersonNote,
            "interaction-list": Interaction,
            "engagement-list": Engagement,
            "donation-list": Donation,
            "address-list": Address,
        }
        self.endpoints = list(self.models_by_endpoint)

    def test_anonymous_user_is_denied(self) -> None:
        for endpoint in self.endpoints:
            with self.subTest(endpoint=endpoint, method="GET"):
                url = reverse(endpoint)
                response = self.client.get(url)
                self.assertEqual(
                    response.status_code,
                    status.HTTP_403_FORBIDDEN,
                    f"Anonymous user should be denied access to {endpoint}",
                )

    def test_public_user_is_denied(self) -> None:
        self.client.force_authenticate(user=self.public_user)
        for endpoint in self.endpoints:
            with self.subTest(endpoint=endpoint, method="GET"):
                url = reverse(endpoint)
                response = self.client.get(url)
                self.assertEqual(
                    response.status_code,
                    status.HTTP_403_FORBIDDEN,
                    f"Public user should be denied access to {endpoint}",
                )

            # Test write access as well
            with self.subTest(endpoint=endpoint, method="POST"):
                url = reverse(endpoint)
                response = self.client.post(url, data={})
                self.assertEqual(
                    response.status_code,
                    status.HTTP_403_FORBIDDEN,
                    f"Public user should be denied write access to {endpoint}",
                )

    def test_staff_without_permissions_are_denied(self) -> None:
        # Being staff lets somebody log in, but grants no access to any record by itself, just
        # as in the Django admin. This staff member holds no permission and no filter grant.
        self.client.force_authenticate(user=self.staff_user)
        for endpoint in self.endpoints:
            with self.subTest(endpoint=endpoint, method="GET"):
                response = self.client.get(reverse(endpoint))
                self.assertEqual(
                    response.status_code,
                    status.HTTP_403_FORBIDDEN,
                    f"Staff without any permission should be denied access to {endpoint}",
                )

    def test_staff_holding_the_view_permission_are_allowed(self) -> None:
        for endpoint, model in self.models_by_endpoint.items():
            with self.subTest(endpoint=endpoint, method="GET"):
                self.staff_user.user_permissions.set(
                    [
                        Permission.objects.get_by_natural_key(
                            f"view_{model._meta.model_name}",
                            model._meta.app_label,
                            model._meta.model_name,
                        )
                    ]
                )
                # Django caches a user's permissions on the user object, so reload it.
                self.client.force_authenticate(user=Person.objects.get(pk=self.staff_user.pk))
                response = self.client.get(reverse(endpoint))
                self.assertEqual(
                    response.status_code,
                    status.HTTP_200_OK,
                    f"Staff holding view_{model._meta.model_name} should be allowed {endpoint}",
                )
