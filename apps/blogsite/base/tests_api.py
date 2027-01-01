"""
Wagtail's API v3, which a website switches on with WAGTAIL_API_ENABLED to create pages with a token.
"""
from importlib.util import find_spec, module_from_spec

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import TestCase, override_settings
from wagtail.models import APIToken, GroupPagePermission, Page, Site

from blogsite.base.models import StandardPage, TwoColumnsPage
from blogsite.blog.models import BlogIndexPage, BlogPage, EventIndexPage, EventPage


def urlpatterns_with_api():
    # blogsite.urls reads the setting only once, when it is imported. This loads a second copy of it.
    spec = find_spec('blogsite.urls')
    urls = module_from_spec(spec)
    with override_settings(WAGTAIL_API_ENABLED=True):
        spec.loader.exec_module(urls)
    return urls.urlpatterns


urlpatterns = urlpatterns_with_api()

TEXT = '<p>Alle <a href="https://example.com/antrag/">Formulare</a></p>'
BODY = [{"type": "paragraph_block", "value": TEXT}]


class ApiSwitchedOffTest(TestCase):
    def test_not_reachable_by_default(self):
        self.assertEqual(self.client.get("/api/v3/pages/").status_code, 404)


@override_settings(ROOT_URLCONF=__name__)
class PageApiTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        root = Page.objects.get(depth=1)
        cls.home = root.add_child(instance=Page(title="Home", slug="home-api-test"))
        cls.other_home = root.add_child(instance=Page(title="Other", slug="other-api-test"))
        cls.blog_index = cls.home.add_child(instance=BlogIndexPage(title="Blog", slug="blog"))
        cls.event_index = cls.home.add_child(instance=EventIndexPage(title="Events", slug="events"))
        Site.objects.create(hostname="testserver", root_page=cls.home, site_name="Test")
        # may create pages below the home page of one website, but not publish them
        cls.group = Group.objects.create(name="API")
        cls.allow("add_page")
        user = get_user_model().objects.create_user("api", "api@example.com")
        user.groups.add(cls.group)
        cls.token = APIToken.create_token(user=user, name="test")[1]

    @classmethod
    def allow(cls, codename):
        permission = Permission.objects.get(content_type__app_label="wagtailcore", codename=codename)
        GroupPagePermission.objects.create(group=cls.group, page=cls.home, permission=permission)

    def headers(self):
        return {"authorization": f"Bearer {self.token}"}

    def create(self, parent=None, page_type="base.StandardPage", headers=None, action=None, **fields):
        meta = {"type": page_type, "parent_id": (parent or self.home).pk}
        if action:
            meta["action"] = action
        data = {"title": "Mitgliedschaft", "slug": "mitgliedschaft", "introduction": "Alle Formulare", "body": BODY,
                "meta": meta, **fields}
        return self.client.post("/api/v3/pages/", data, content_type="application/json",
                                headers=self.headers() if headers is None else headers)

    def assertDraft(self, response, model):
        self.assertEqual(response.status_code, 201, response.content)
        page = model.objects.get(pk=response.json()["id"])
        self.assertFalse(page.live)
        self.assertEqual(page.introduction, "Alle Formulare")
        self.assertIn("https://example.com/antrag/", str(page.body))
        return page

    def test_creates_a_draft(self):
        page = self.assertDraft(self.create(), StandardPage)
        self.assertEqual(self.client.get("/mitgliedschaft/").status_code, 404)
        # a visitor doesn't see the draft in the API either
        self.assertEqual(self.client.get(f"/api/v3/pages/{page.pk}/").status_code, 404)

    def test_page_with_two_columns(self):
        page = self.assertDraft(self.create(page_type="base.TwoColumnsPage", right_body=BODY), TwoColumnsPage)
        self.assertIn("https://example.com/antrag/", str(page.right_body))

    def test_blog_article(self):
        response = self.create(self.blog_index, "blog.BlogPage", subtitle="Kurz", date_published="2027-01-02", tags=["Haushalt"])
        page = self.assertDraft(response, BlogPage)
        self.assertEqual((page.subtitle, str(page.date_published)), ("Kurz", "2027-01-02"))
        self.assertEqual([tag.name for tag in page.get_latest_revision_as_object().tags.all()], ["Haushalt"])

    def test_event(self):
        response = self.create(self.event_index, "blog.EventPage", location="Hannover", start_date="2027-03-01T18:00:00+01:00",
                               end_date="2027-03-01T20:00:00+01:00", with_registration_form=False)
        page = self.assertDraft(response, EventPage)
        self.assertEqual((page.location, page.start_date.isoformat()), ("Hannover", "2027-03-01T17:00:00+00:00"))
        self.assertFalse(page.with_registration_form)

    def test_event_from_campai_keeps_its_data(self):
        self.allow("change_page")
        event = self.event_index.add_child(instance=EventPage(
            title="Rhetorik", slug="rhetorik", campai_event_id="c1", location="Hannover"))
        response = self.client.patch(
            f"/api/v3/pages/{event.pk}/", {"location": "Celle", "subtitle": "Neu", "meta": {"type": "blog.EventPage"}},
            content_type="application/json", headers=self.headers())
        self.assertEqual(response.status_code, 200, response.content)
        changed = EventPage.objects.get(pk=event.pk).get_latest_revision_as_object()
        self.assertEqual((changed.location, changed.subtitle), ("Hannover", "Neu"))

    def test_needs_a_valid_token(self):
        for headers in ({}, {"authorization": "Bearer "}, {"authorization": "Bearer wagtail_wrong"}):
            self.assertEqual(self.create(headers=headers).status_code, 401)
        self.assertFalse(StandardPage.objects.exists())

    def test_login_of_the_admin_is_no_token(self):
        self.client.force_login(get_user_model().objects.create_superuser("admin", "admin@example.com", "password"))
        self.assertEqual(self.create(headers={}).status_code, 401)
        self.assertFalse(StandardPage.objects.exists())

    def test_publishing_needs_the_permission(self):
        self.assertEqual(self.create(action="publish").status_code, 403)
        self.assertFalse(StandardPage.objects.exists())
        self.allow("publish_page")
        self.assertEqual(self.create(action="publish").status_code, 201)
        self.assertEqual(self.client.get("/mitgliedschaft/").status_code, 200)

    def test_only_below_the_allowed_page(self):
        self.assertEqual(self.create(parent=self.other_home).status_code, 403)
        self.assertFalse(StandardPage.objects.exists())

    def test_no_public_description(self):
        for address in ("openapi.json", "docs/"):
            self.assertEqual(self.client.get(f"/api/v3/{address}").status_code, 404)
