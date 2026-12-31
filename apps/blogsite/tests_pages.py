"""
Opens every kind of public page of a site. Together with the other tests this is the gate for the updates that are
merged automatically (.github/workflows/pull-request.yaml): a new version of Django, Wagtail or another package that
breaks a page, a form or an image has to fail here.
"""
import shutil
import tempfile
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django_recaptcha.client import RecaptchaResponse
from wagtail.contrib.forms.models import FormSubmission
from wagtail.images.models import Image
from wagtail.images.tests.utils import get_test_image_file
from wagtail.models import Page, Site

from blogsite.base.models import (FormField, FormPage, HomePage, People, PersonsPage, StandardPage, TwoColumnsFormPage,
                                  TwoColumnsPage)
from blogsite.blog.models import BlogIndexPage, BlogPage, BlogPeopleRelationship, EventIndexPage, EventPage


class PublicPagesTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.media_root = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.media_root, ignore_errors=True)
        # no Varnish to purge, two posts per page for the pagination
        cls.enterClassContext(override_settings(MEDIA_ROOT=cls.media_root, WAGTAILFRONTENDCACHE={},
                                                ALLOWED_HOSTS=["testserver"], BLOGSITE_PAGE_SIZE=2))
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        cls.image = Image.objects.create(title="Picture", file=get_test_image_file(size=(1200, 800)))
        body = [
            ("heading_block", {"heading_text": "Heading of the body", "size": "h2"}),
            ("paragraph_block", "<p>Paragraph with <b>bold</b> text</p>"),
            ("image_block", {"image": cls.image, "caption": "Caption of the picture", "attribution": ""}),
            ("video_block", {"video_id": "video-1", "ratio": "16x9"}),
            ("block_quote", {"text": "Text of the quote", "attribute_name": "Mary"}),
        ]
        person = [("person", {"first_name": "Paula", "surname": "Person", "photo": cls.image,
                              "biography": "<p>Biography of Paula</p>"})]

        root = Page.get_first_root_node()
        cls.home = root.add_child(instance=HomePage(title="Home of the blog", slug="home-of-the-blog",
                                                    image=cls.image, hero_text="Text of the hero", body=body))
        cls.site = Site.objects.get(is_default_site=True)
        cls.site.root_page = cls.home
        cls.site.save()

        cls.standard = cls.add(StandardPage(title="About us", slug="about", image=cls.image, body=body))
        cls.two_columns = cls.add(TwoColumnsPage(title="Two columns", slug="two", body=body, right_body=body))
        cls.persons = cls.add(PersonsPage(title="Our people", slug="people", body=person))

        author = People.objects.create(first_name="Anna", last_name="Author", slug="anna-author", site=cls.site)
        cls.blog = cls.add(BlogIndexPage(title="Articles", slug="articles"))
        cls.posts = []
        for number in range(1, 4):
            post = cls.blog.add_child(instance=BlogPage(title=f"Article {number}", slug=f"article-{number}",
                                                        image=cls.image, body=body))
            BlogPeopleRelationship.objects.create(page=post, people=author)
            cls.posts.append(post)
        cls.posts[0].tags.add("garden")
        cls.posts[0].save()

        start = timezone.now() + timedelta(days=30)
        cls.events = cls.add(EventIndexPage(title="Events", slug="events"))
        cls.event = cls.events.add_child(instance=EventPage(title="Reading", slug="reading", image=cls.image, body=body,
                                                            start_date=start, end_date=start + timedelta(hours=2)))

        cls.forms = []
        for model, slug in ((FormPage, "contact"), (TwoColumnsFormPage, "contact-two")):
            form = cls.add(model(title=f"Form {slug}", slug=slug, body=body, subject="Contact form",
                                 thank_you_text="<p>Thank you very much</p>",
                                 from_address="site@example.com", to_address="owner@example.com"))
            FormField.objects.create(page=form, label="Your name", field_type="singleline", required=True)
            cls.forms.append(form)

        cls.home.featured_section_1_title = "Section with articles"
        cls.home.featured_section_1 = cls.blog
        cls.home.featured_section_1_number = 3
        cls.home.save()

    @classmethod
    def add(cls, page):
        page.show_in_menus = True
        return cls.home.add_child(instance=page)

    def test_every_page_opens_with_its_title(self):
        pages = [self.home, self.standard, self.two_columns, self.persons, self.blog, *self.posts, self.events,
                 self.event, *self.forms]
        for page in pages:
            with self.subTest(page=page.title):
                self.assertContains(self.client.get(page.get_url()), page.title)

    def test_blocks_of_the_body(self):
        response = self.client.get(self.standard.get_url())
        for text in ("Heading of the body", "<b>bold</b>", "Caption of the picture", "video-1", "Text of the quote"):
            with self.subTest(text=text):
                self.assertContains(response, text)
        self.assertContains(self.client.get(self.persons.get_url()), "Biography of Paula")

    def test_home_page_shows_the_section_and_the_menu(self):
        response = self.client.get("/")
        for text in ("Section with articles", "Article 3", f'href="{self.standard.get_url()}"'):
            with self.subTest(text=text):
                self.assertContains(response, text)

    def test_picture_is_resized(self):
        # the resized pictures of the other tests are still in the cache, but no longer in the database
        cache.clear()
        self.client.get(self.standard.get_url())
        rendition = self.image.renditions.first()
        self.assertIsNotNone(rendition, "the page has not created a resized picture")
        self.assertTrue(rendition.file.storage.exists(rendition.file.name))

    def test_posts_are_paginated(self):
        first = self.client.get(self.blog.get_url())
        self.assertContains(first, "Article 3")
        self.assertNotContains(first, "Article 1")
        self.assertContains(self.client.get(self.blog.get_url() + "?page=2"), "Article 1")

    def test_posts_of_a_tag_and_of_a_year(self):
        response = self.client.get(self.blog.get_url() + "tags/garden/")
        self.assertContains(response, "Article 1")
        self.assertNotContains(response, "Article 3")
        self.assertRedirects(self.client.get(self.blog.get_url() + "tags/nothing/"), self.blog.get_url())
        self.assertContains(self.client.get(self.blog.get_url(), {"year": timezone.localdate().year}), "Article 3")
        self.assertNotContains(self.client.get(self.blog.get_url(), {"year": 1999}), "Article 3")

    def test_search(self):
        self.assertContains(self.client.get(reverse("search"), {"q": "Article"}), "Article 2")
        self.assertNotContains(self.client.get(reverse("search"), {"q": "Bicycle"}), "Article 2")

    def test_sitemap(self):
        self.assertContains(self.client.get("/sitemap.xml"), self.posts[0].get_url())

    def test_unknown_address(self):
        self.assertEqual(self.client.get("/does-not-exist/").status_code, 404)

    def test_forms_are_stored_and_sent(self):
        for page in self.forms:
            # the answer of Google to a solved captcha, without asking Google
            captcha_solved = mock.patch("django_recaptcha.fields.client.submit",
                                        return_value=RecaptchaResponse(is_valid=True))
            with self.subTest(page=page.title), captcha_solved:
                mail.outbox.clear()
                response = self.client.post(page.get_url(), {"your_name": "Carl", "g-recaptcha-response": "x"})
                self.assertContains(response, "Thank you very much")
                self.assertEqual(FormSubmission.objects.get(page=page).form_data, {"your_name": "Carl"})
                self.assertEqual([message.to for message in mail.outbox], [["owner@example.com"]])

    def test_form_without_captcha_is_refused(self):
        self.client.post(self.forms[0].get_url(), {"your_name": "Carl"})
        self.assertFalse(FormSubmission.objects.exists())
        self.assertEqual(mail.outbox, [])
