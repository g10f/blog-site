from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe
from wagtail.api.v3.auth import BearerTokenAuth
from wagtail.models import Site

from blogsite.base.models import Speaker
from blogsite.blog.models import EventPage, EventTemplate, get_campai_event_index


@require_safe
@never_cache
def campai_choices(request):
    """The event templates and speakers a campai event can name in its categories, with the keys the sync compares
    (see update_or_create_event_from_campai). The tool that creates the events in campai offers them for selection, so
    that no event names a speaker or template the website doesn't know. With the addresses of the published event pages, so
    that the tool can link to them.

    Needs a token of Wagtail (manage.py api_tokens, sent as "Authorization: Bearer ...") whose user may view speakers
    and event templates: the list tells which speakers have left and which topics are not announced yet. Wagtail's own
    API v3 has only pages and sites, so just its login is used here; the API itself needs WAGTAIL_API_ENABLED."""
    if not settings.CAMPAI_API_URL:
        raise Http404("This website shows no campai events.")
    # sets request.user to the user of the token; the login of the admin doesn't count here
    if BearerTokenAuth()(request) is None:
        return JsonResponse({"error": "A valid API token is required."}, status=401, headers={"WWW-Authenticate": "Bearer"})
    if not request.user.has_perms(["base.view_speaker", "blog.view_eventtemplate"]):
        raise PermissionDenied
    # looked up like the sync does it for a new event, and not offered by the other sites of this installation
    event_index = get_campai_event_index()
    site = event_index.get_site()
    if Site.find_for_request(request) != site:
        raise Http404("This site shows no campai events.")

    templates = EventTemplate.objects.filter(site=site, locale=event_index.locale).order_by("name", "pk")
    speakers = Speaker.objects.filter(site=site).order_by("last_name", "first_name")
    pages = EventPage.objects.live().public().descendant_of(site.root_page).filter(campai_event_id__isnull=False)
    return JsonResponse({
        "templates": [{"key": template.campai_key, "name": template.name, "subtitle": template.subtitle}
                      for template in templates],
        # with those who are not active any more, because events may still name them
        "speakers": [{"key": speaker.slug, "name": str(speaker), "is_active": speaker.is_active} for speaker in speakers],
        "events": [{"campai_id": page.campai_event_id, "url": page.get_full_url(request)} for page in pages.order_by("pk")],
    })
