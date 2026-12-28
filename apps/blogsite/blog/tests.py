import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from wagtail.admin.rich_text.converters.contentstate import ContentstateConverter
from wagtail.admin.rich_text import get_rich_text_editor_widget
from wagtail.admin.panels import get_edit_handler
from wagtail.models import APIToken, Page, Site

from blogsite.base.models import Speaker
from blogsite.blog.campai_text import campai_details_html
from blogsite.blog.models import (BlogIndexPage, EventIndexPage, EventPage, EventTemplate, campai_details_body,
                                  freeze_past_event_pages, stream_content, update_or_create_event_from_campai)


class CampaiDetailsTest(TestCase):
    """The details of a campai event (Markdown) become a rich text block with only what the editor knows."""

    def test_formatting_is_kept(self):
        html = campai_details_html("Ein **Vortrag** mit *Musik*\n\n- eins\n- [Anmeldung](https://example.com/a?x=1&y=2)\n")
        self.assertIn("<strong>Vortrag</strong>", html)
        self.assertIn("<em>Musik</em>", html)
        self.assertIn("<li>eins</li>", html)
        self.assertIn('<a href="https://example.com/a?x=1&amp;y=2">Anmeldung</a>', html)

    def test_html_in_the_markdown_shows_as_text(self):
        html = campai_details_html('Hallo <script>alert(1)</script> <img src=x onerror="alert(2)"> A & B')
        self.assertNotIn("<script", html)
        self.assertNotIn("<img", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertIn("A &amp; B", html)

    def test_links_other_than_web_and_mail_become_text(self):
        html = campai_details_html("[klick](javascript:alert(1)) und [Mail](mailto:info@example.com)")
        self.assertNotIn("javascript", html.replace("klick", ""))
        self.assertIn("klick", html)
        self.assertIn('<a href="mailto:info@example.com">Mail</a>', html)

    def test_unknown_formats_are_mapped(self):
        html = campai_details_html("# Programm\n\n`code`\n\n> Zitat\n\n![Bild](https://example.com/b.png)\n")
        self.assertIn("<h2>Programm</h2>", html)
        self.assertNotIn("<h1", html)
        self.assertNotIn("<code", html)
        self.assertNotIn("<blockquote", html)
        self.assertIn("Zitat", html)
        self.assertIn("Bild", html)
        self.assertNotIn("<img", html)

    def test_the_editor_reads_and_writes_it_unchanged(self):
        details = ("# Programm\n\nEin **Vortrag** mit *Musik*\n\n- eins\n\n- zwei\n\nDann:\n\n1. erstens\n\n---\n\n"
                   "[Anmeldung](https://example.com/a) <img src=x>\n")
        html = campai_details_html(details)
        converter = ContentstateConverter(get_rich_text_editor_widget().features)
        roundtrip = converter.to_database_format(converter.from_database_format(html))
        self.assertEqual(converter.to_database_format(converter.from_database_format(roundtrip)), roundtrip)
        for text in ("Programm</h2>", "<b>Vortrag</b>", "<i>Musik</i>", "zwei</li>", "erstens</li></ol>",
                     "<hr/>", 'href="https://example.com/a"', "&lt;img src=x&gt;"):
            self.assertIn(text, roundtrip)


class CampaiDetailsBodyTest(TestCase):
    def test_details_become_a_text_block(self):
        index = Page.get_first_root_node().add_child(instance=BlogIndexPage(title="Events", slug="events"))
        body = campai_details_body({"info": {"details": "Ein **Vortrag**"}})
        event = index.add_child(instance=EventPage(title="Event", slug="event", body=body))
        event.refresh_from_db()
        self.assertEqual([block.block_type for block in event.body], ["paragraph_block"])
        self.assertIn("<strong>Vortrag</strong>", str(event.body))
        # the stored body (with ids) and the new one (JSON) count as the same, so a sync saves no new revision
        self.assertEqual(stream_content(event.body), stream_content(body))

    def test_no_details_give_an_empty_body(self):
        self.assertEqual(json.loads(campai_details_body({"info": {}})), [])


class CampaiEventTemplateTest(TestCase):
    """The template of a campai event is named by the category "Vorlage:<key>", without it by the campai title."""

    @classmethod
    def setUpTestData(cls):
        root = Page.get_first_root_node()
        home = root.add_child(instance=Page(title="Home", slug="home-template-test"))
        cls.site = Site.objects.create(hostname="template-test.example.com", root_page=home, site_name="Test")
        cls.event_index = home.add_child(instance=EventIndexPage(title="Events", slug="events-template-test"))
        cls.template = EventTemplate.objects.create(site=cls.site, name="Schreibwerkstatt – Modul 2")

    def sync(self, campai_id, title, categories):
        event_data = {
            "_id": campai_id,
            "info": {"title": title, "description": "", "details": "", "categories": categories},
            "offer": {"rates": [], "availability": {"toType": "start"}},
            "period": {"from": "2027-01-16T09:00:00+01:00", "to": "2027-01-16T16:00:00+01:00"},
            "settings": {"maxAttendees": 12},
            "cancelation": None,
            "statistics": {"confirmed": 0},
        }
        with override_settings(CAMPAI_EVENT_INDEX_PAGE_ID=self.event_index.pk):
            update_or_create_event_from_campai(event_data)
        return EventPage.objects.get(campai_event_id=campai_id)

    def test_template_from_category(self):
        page = self.sync("e1", "Schreibwerkstatt – Modul 2, 16.01.2027 Hannover",
                         [{"name": "Ort:Hannover"}, {"name": "Vorlage:schreibwerkstatt-modul-2"}])
        self.assertEqual(page.event_template, self.template)
        # titled like the template, the date and location are shown on the page anyway
        self.assertEqual(page.title, "Schreibwerkstatt – Modul 2")

    def test_two_events_of_one_template(self):
        first = self.sync("e1", "Schreibwerkstatt – Modul 2, 16.01.2027", [{"name": "Vorlage:schreibwerkstatt-modul-2"}])
        # the name instead of the key, with another dash and spaces: the same key
        second = self.sync("e2", "Schreibwerkstatt – Modul 2, 20.03.2027", [{"name": "Vorlage: Schreibwerkstatt -  Modul 2"}])
        self.assertEqual(first.event_template, self.template)
        self.assertEqual(second.event_template, self.template)
        self.assertNotEqual(first.slug, second.slug)

    def test_key_is_made_once(self):
        self.assertEqual(self.template.campai_key, "schreibwerkstatt-modul-2")
        self.template.name = "Reden schreiben"
        self.template.full_clean()
        self.template.save()
        self.assertEqual(self.template.campai_key, "schreibwerkstatt-modul-2")
        # a renamed template keeps its events
        page = self.sync("e1", "Schreibwerkstatt, 16.01.2027", [{"name": "Vorlage:schreibwerkstatt-modul-2"}])
        self.assertEqual(page.event_template, self.template)
        self.assertEqual(page.title, "Reden schreiben")

    def test_key_of_a_long_name(self):
        template = EventTemplate.objects.create(site=self.site, name="Offene Fragestunde für neu gewählte Kommunalpolitiker")
        self.assertEqual(template.campai_key, "offene-fragestunde-für-neu-gewählte")
        self.assertEqual(len(EventTemplate.objects.create(site=self.site, name="x" * 100).campai_key), 52)

    def test_same_key(self):
        # made from the name it gets a number, typed in it is refused
        same_name = EventTemplate.objects.create(site=self.site, name="Schreibwerkstatt Modul 2")
        self.assertEqual(same_name.campai_key, "schreibwerkstatt-modul-2-2")
        same_name.campai_key = "Schreibwerkstatt – Modul 2"
        with self.assertRaises(ValidationError) as error:
            same_name.clean()
        self.assertIn("campai_key", error.exception.message_dict)

    def test_key_in_form(self):
        form_class = get_edit_handler(EventTemplate).get_form_class()
        user = get_user_model().objects.create_superuser("admin", "admin@example.com", "password")
        form = form_class(instance=self.template, for_user=user)
        self.assertEqual(form["campai_key"].value(), "schreibwerkstatt-modul-2")

    def test_template_from_title_without_category(self):
        page = self.sync("e1", "Schreibwerkstatt - Modul 2", [])
        self.assertEqual(page.event_template, self.template)
        self.assertEqual(page.title, "Schreibwerkstatt – Modul 2")

    def test_no_template(self):
        page = self.sync("e1", "Rhetorik, 06.02.2027", [{"name": "Vorlage:Rhetorik"}])
        self.assertIsNone(page.event_template)
        self.assertEqual(page.title, "Rhetorik, 06.02.2027")

    def test_subtitle_on_index_page(self):
        # The subtitle of the event is shown, or the one of its template if the event has none.
        self.template.subtitle = "Subtitle of the template"
        self.template.save()
        categories = [{"name": "Vorlage:schreibwerkstatt-modul-2"}]
        self.sync("e1", "Schreibwerkstatt – Modul 2, 16.01.2027", categories)

        response = self.client.get(self.event_index.get_url(), headers={"host": self.site.hostname})
        self.assertContains(response, '<div class="d-none d-sm-block card-subtitle">Subtitle of the template</div>', html=True)

        page = self.sync("e2", "Schreibwerkstatt – Modul 2, 20.03.2027", categories)
        page.subtitle = "Subtitle of the event"
        page.save_revision().publish()

        response = self.client.get(self.event_index.get_url(), headers={"host": self.site.hostname})
        self.assertContains(response, '<div class="d-none d-sm-block card-subtitle">Subtitle of the event</div>', html=True)


class CampaiChoicesTest(TestCase):
    """The list of the event templates and speakers for the tool that creates the campai events."""

    @classmethod
    def setUpTestData(cls):
        root = Page.get_first_root_node()
        home = root.add_child(instance=Page(title="Home", slug="home-choices-test"))
        cls.site = Site.objects.create(hostname="choices-test.example.com", root_page=home, site_name="Test")
        cls.event_index = home.add_child(instance=EventIndexPage(title="Events", slug="events-choices-test"))
        other_home = root.add_child(instance=Page(title="Other", slug="other-choices-test"))
        cls.other_site = Site.objects.create(hostname="other.example.com", root_page=other_home, site_name="Other")
        EventTemplate.objects.create(site=cls.site, name="Rechte und Pflichten von Mandatsträgern", subtitle="Kurz")
        EventTemplate.objects.create(site=cls.other_site, name="Template of the other site")
        Speaker.objects.create(site=cls.site, first_name="Hans Martin", last_name="Beispiel", slug="hans-martin-beispiel")
        Speaker.objects.create(site=cls.site, first_name="Erika", last_name="Ehemals", slug="erika-ehemals", is_active=False)
        Speaker.objects.create(site=cls.other_site, first_name="Other", last_name="Speaker", slug="other-speaker")

        cls.event = cls.event_index.add_child(instance=EventPage(title="Rhetorik", slug="rhetorik", campai_event_id="c1"))
        cls.event_index.add_child(instance=EventPage(title="Draft", slug="draft", campai_event_id="c2", live=False))
        cls.event_index.add_child(instance=EventPage(title="Not from campai", slug="own"))
        other_home.add_child(instance=EventPage(title="Other", slug="other", campai_event_id="c3"))

        cls.user = get_user_model().objects.create_user("tool", "tool@example.com")
        cls.view_permissions = Permission.objects.filter(codename__in=["view_speaker", "view_eventtemplate"])
        cls.user.user_permissions.set(cls.view_permissions)
        cls.api_token, cls.token = APIToken.create_token(user=cls.user, name="test")

    def get(self, host, api_url="https://campai.example.com/", token=None):
        headers = {"host": host, "authorization": f"Bearer {self.token if token is None else token}"}
        with override_settings(CAMPAI_API_URL=api_url, CAMPAI_EVENT_INDEX_PAGE_ID=self.event_index.pk):
            return self.client.get("/campai/choices.json", headers=headers)

    def test_choices_of_the_site(self):
        response = self.get(self.site.hostname)
        self.assertEqual(response.json(), {
            "templates": [{"key": "rechte-und-pflichten-von-mandatsträgern",
                           "name": "Rechte und Pflichten von Mandatsträgern", "subtitle": "Kurz"}],
            "speakers": [{"key": "hans-martin-beispiel", "name": "Hans Martin Beispiel", "is_active": True},
                         {"key": "erika-ehemals", "name": "Erika Ehemals", "is_active": False}],
            "events": [{"campai_id": "c1", "url": self.event.full_url}]})
        self.assertTrue(self.event.full_url.startswith("http"))
        self.assertIn("no-store", response["Cache-Control"])

    def test_only_with_a_valid_token(self):
        self.assertEqual(self.get(self.site.hostname, token="").status_code, 401)
        self.assertEqual(self.get(self.site.hostname, token="wagtail_wrong").status_code, 401)
        # the login of an administrator is no token
        self.client.force_login(get_user_model().objects.create_superuser("admin", "admin@example.com", "password"))
        response = self.get(self.site.hostname, token="")
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("speakers", response.json())

    def test_revoked_token_and_inactive_user(self):
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.get(self.site.hostname).status_code, 401)
        self.user.is_active = True
        self.user.save()
        self.assertEqual(self.get(self.site.hostname).status_code, 200)
        self.api_token.revoke()
        self.assertEqual(self.get(self.site.hostname).status_code, 401)

    def test_needs_both_permissions(self):
        for permission in self.view_permissions:
            self.user.user_permissions.set([permission])
            self.assertEqual(self.get(self.site.hostname).status_code, 403)

    def test_not_on_other_sites(self):
        self.assertEqual(self.get(self.other_site.hostname).status_code, 404)

    def test_not_without_campai(self):
        self.assertEqual(self.get(self.site.hostname, api_url="").status_code, 404)


class FreezeEventPageTest(TestCase):
    """A past event page gets the content of its template and is unlinked, so that a revised template doesn't change it."""

    @classmethod
    def setUpTestData(cls):
        root = Page.get_first_root_node()
        home = root.add_child(instance=Page(title="Home", slug="home-freeze-test"))
        cls.site = Site.objects.create(hostname="freeze-test.example.com", root_page=home, site_name="Test")
        cls.event_index = home.add_child(instance=EventIndexPage(title="Events", slug="events-freeze-test"))

    def setUp(self):
        self.template = EventTemplate.objects.create(
            site=self.site, name="Schreibwerkstatt - Modul 2", subtitle="Eine gute Rede schreiben",
            introduction="Lernziele", additional_infos="<p>Zielgruppe</p>",
            body=json.dumps([{"type": "paragraph_block", "value": "<p>Alter Text</p>"}]))
        self.template.tags.add("Schreibwerkstatt")
        self.template.save()

    def event_data(self, campai_id, start, end):
        return {
            "_id": campai_id,
            "info": {"title": "Schreibwerkstatt - Modul 2", "description": "Kurz", "details": "Details aus Campai",
                     "categories": [{"name": "Vorlage:schreibwerkstatt-modul-2"}]},
            "offer": {"rates": [], "availability": {"toType": "start"}},
            "period": {"from": start, "to": end},
            "settings": {"maxAttendees": 12},
            "cancelation": None,
            "statistics": {"confirmed": 3},
        }

    def sync(self, event_data):
        with override_settings(CAMPAI_EVENT_INDEX_PAGE_ID=self.event_index.pk):
            update_or_create_event_from_campai(event_data)
        return EventPage.objects.get(campai_event_id=event_data["_id"])

    def test_past_event_keeps_its_text(self):
        page = self.sync(self.event_data("past", "2025-10-26T09:00:00+01:00", "2025-10-26T15:00:00+01:00"))
        self.assertEqual(page.event_template, self.template)
        upcoming = self.sync(self.event_data("upcoming", "2099-01-16T09:00:00+01:00", "2099-01-16T15:00:00+01:00"))

        freeze_past_event_pages()
        page.refresh_from_db()
        self.assertIsNone(page.event_template)
        self.assertEqual(page.subtitle, "Eine gute Rede schreiben")
        self.assertEqual(page.introduction, "Lernziele")
        self.assertEqual(page.additional_infos, "<p>Zielgruppe</p>")
        self.assertEqual(stream_content(page.body), [("paragraph_block", "<p>Alter Text</p>")])
        self.assertEqual([tag.name for tag in page.tags.all()], ["Schreibwerkstatt"])
        self.assertTrue(page.live)
        self.assertFalse(page.has_unpublished_changes)

        # the template is revised: the past page keeps the old text, the coming one shows the new
        self.template.introduction = "Neuer Text"
        self.template.save()
        page = self.sync(self.event_data("past", "2025-10-26T09:00:00+01:00", "2025-10-26T15:00:00+01:00"))
        self.assertIsNone(page.event_template)
        self.assertEqual(page.introduction, "Lernziele")
        self.assertEqual(stream_content(page.body), [("paragraph_block", "<p>Alter Text</p>")])
        upcoming.refresh_from_db()
        self.assertEqual(upcoming.event_template, self.template)
        self.assertEqual(upcoming.introduction, "")

    def test_own_content_of_the_page_wins(self):
        page = self.sync(self.event_data("past", "2025-10-26T09:00:00+01:00", "2025-10-26T15:00:00+01:00"))
        page.subtitle = "Eigener Untertitel"
        page.save_revision().publish()

        freeze_past_event_pages()
        page.refresh_from_db()
        self.assertEqual(page.subtitle, "Eigener Untertitel")
        self.assertEqual(page.introduction, "Lernziele")

    def test_attendees_of_a_past_event_are_still_updated(self):
        data = self.event_data("past", "2025-10-26T09:00:00+01:00", "2025-10-26T15:00:00+01:00")
        self.sync(data)
        freeze_past_event_pages()
        data["statistics"]["confirmed"] = 5
        data["info"]["title"] = "Anderer Titel"
        page = self.sync(data)
        self.assertEqual(page.confirmed_attendees, 5)
        self.assertEqual(page.title, "Schreibwerkstatt - Modul 2")

    def test_page_offline_stays_offline(self):
        page = self.sync(self.event_data("past", "2025-10-26T09:00:00+01:00", "2025-10-26T15:00:00+01:00"))
        page.unpublish()

        freeze_past_event_pages()
        page.refresh_from_db()
        self.assertFalse(page.live)
        self.assertEqual(page.event_template, self.template)

    def test_draft_gets_the_content_too(self):
        page = self.sync(self.event_data("past", "2025-10-26T09:00:00+01:00", "2025-10-26T15:00:00+01:00"))
        page.subtitle = "Entwurf"
        page.save_revision()

        freeze_past_event_pages()
        page.refresh_from_db()
        self.assertIsNone(page.event_template)
        self.assertEqual(page.subtitle, "Eine gute Rede schreiben")
        self.assertTrue(page.has_unpublished_changes)
        draft = page.get_latest_revision_as_object()
        self.assertIsNone(draft.event_template)
        self.assertEqual(draft.subtitle, "Entwurf")
        self.assertEqual(draft.introduction, "Lernziele")
        self.assertEqual([tag.name for tag in draft.tags.all()], ["Schreibwerkstatt"])

    def test_second_run_adds_no_revision(self):
        page = self.sync(self.event_data("past", "2025-10-26T09:00:00+01:00", "2025-10-26T15:00:00+01:00"))
        freeze_past_event_pages()
        revisions = page.revisions.count()
        freeze_past_event_pages()
        self.sync(self.event_data("past", "2025-10-26T09:00:00+01:00", "2025-10-26T15:00:00+01:00"))
        self.assertEqual(page.revisions.count(), revisions)

    def test_failure_leaves_no_revision(self):
        page = self.sync(self.event_data("past", "2025-10-26T09:00:00+01:00", "2025-10-26T15:00:00+01:00"))
        revisions = page.revisions.count()
        with mock.patch("wagtail.models.Revision.publish", side_effect=RuntimeError("publish failed")), \
                self.assertLogs("blogsite.blog.models", level="ERROR"):
            freeze_past_event_pages()
        page.refresh_from_db()
        self.assertEqual(page.event_template, self.template)
        self.assertEqual(page.revisions.count(), revisions)

    def test_event_moved_into_the_past_is_frozen(self):
        page = self.sync(self.event_data("moved", "2099-01-16T09:00:00+01:00", "2099-01-16T15:00:00+01:00"))
        page = self.sync(self.event_data("moved", "2025-10-26T09:00:00+01:00", "2025-10-26T15:00:00+01:00"))
        self.assertEqual(page.end_date.year, 2025)
        freeze_past_event_pages()
        page.refresh_from_db()
        self.assertIsNone(page.event_template)
        self.assertEqual(page.introduction, "Lernziele")

    def test_meta_description(self):
        page = self.sync(self.event_data("upcoming", "2099-01-16T09:00:00+01:00", "2099-01-16T15:00:00+01:00"))
        # from the template, the page has no introduction of its own
        self.assertEqual(page.meta_description, "Lernziele")
        page.search_description = "Für Suchmaschinen"
        self.assertEqual(page.meta_description, "Für Suchmaschinen")
