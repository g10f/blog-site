from django.conf import settings
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe
from wagtail.models import Site

from blogsite.base.models import Speaker
from blogsite.blog.models import EventTemplate, get_campai_event_index


@require_safe
@never_cache
def campai_choices(request):
    """The event templates and speakers a campai event can name in its categories, with the keys the sync compares
    (see update_or_create_event_from_campai). The tool that creates the events in campai offers them for selection, so
    that no event names a speaker or template the website doesn't know. Read without a login: it holds
    names and subtitles only, of speakers and topics made for the public event pages, some of them not used yet."""
    if not settings.CAMPAI_API_URL:
        raise Http404("This website shows no campai events.")
    # looked up like the sync does it for a new event, and not offered by the other sites of this installation
    event_index = get_campai_event_index()
    site = event_index.get_site()
    if Site.find_for_request(request) != site:
        raise Http404("This site shows no campai events.")

    templates = EventTemplate.objects.filter(site=site, locale=event_index.locale).order_by("name", "pk")
    speakers = Speaker.objects.filter(site=site).order_by("last_name", "first_name")
    return JsonResponse({
        "templates": [{"key": template.campai_key(), "name": template.name, "subtitle": template.subtitle}
                      for template in templates],
        # with those who are not active any more, because events may still name them
        "speakers": [{"key": speaker.slug, "name": str(speaker), "is_active": speaker.is_active} for speaker in speakers],
    })
