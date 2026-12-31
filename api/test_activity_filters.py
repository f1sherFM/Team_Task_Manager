from django.contrib.auth import get_user_model
from django.test import TestCase

from activity.services import log_activity
from workspaces.services import create_workspace


class ActivityActorFilterTests(TestCase):
    def test_global_and_workspace_filters_share_id_validation_and_scope(self):
        User = get_user_model()
        owner = User.objects.create_user("alice")
        outsider = User.objects.create_user("bob")
        mine = create_workspace(owner=owner, name="Mine")
        other = create_workspace(owner=outsider, name="Private")

        def log(ws):
            return log_activity(
                workspace=ws, actor=ws.owner, action="example", target_type="example", target_id="1"
            )

        visible = log(mine)
        log(other)
        self.client.force_login(owner)
        for url in ["/api/activity/", f"/api/workspaces/{mine.slug}/activity/"]:
            for params, ids in [
                ({}, [visible.pk]),
                ({"actor": owner.pk}, [visible.pk]),
                ({"actor": outsider.pk}, []),
                ({"actor": 999_999}, []),
            ]:
                with self.subTest(url=url, params=params):
                    result = self.client.get(url, params)
                    self.assertEqual(result.status_code, 200)
                    self.assertEqual([row["id"] for row in result.json()["results"]], ids)
            for raw in ["alice", "", "2.0", "0", "-1", "9" * 500]:
                with self.subTest(url=url, invalid=raw):
                    result = self.client.get(url, {"actor": raw})
                    self.assertEqual(result.status_code, 400)
                    self.assertIn("user ID", result.json()["actor"])
        self.assertEqual(
            self.client.get(
                f"/api/workspaces/{other.slug}/activity/", {"actor": "bad"}
            ).status_code,
            404,
        )
