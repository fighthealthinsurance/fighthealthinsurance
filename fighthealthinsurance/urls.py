"""fighthealthinsurance URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

import os
from typing import List, Union

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.staticfiles.storage import staticfiles_storage
from django.contrib.staticfiles.urls import staticfiles_urlpatterns
from django.http import HttpRequest, HttpResponseBase, HttpResponseNotFound
from django.urls import URLPattern, URLResolver, include, path, re_path
from django.views.decorators.cache import cache_control, cache_page
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters
from django.views.generic.base import RedirectView

from fhi_users.fight_paperwork import fight_paperwork_only
from fighthealthinsurance.blog import BlogFeed
from fighthealthinsurance import (
    agent_docs,
    assistant_handoff_views,
    appeal_outcomes,
    assistant_terms_views,
    evaluator_accounts,
    fax_views,
    humanjudge_arena_views,
    intake_resume_views,
    paid_reviews,
    pen_test_permission,
    public_rankings,
    staff_views,
    views,
)
from fighthealthinsurance.sitemap import sitemap_view


def no_file_here(request: HttpRequest, path: str) -> HttpResponseBase:
    # Encrypted files are never served by URL; their .url only needs a route.
    return HttpResponseNotFound()


urlpatterns: List[Union[URLPattern, URLResolver]] = [
    # Internal-ish-views
    path("ziggy/rest/", include("fighthealthinsurance.rest_urls")),
    # Add webhook handler
    path(
        "webhook/stripe/",
        csrf_exempt(views.StripeWebhookView.as_view()),
        name="stripe-webhook",
    ),
    path(
        "webhook/stripe",
        csrf_exempt(views.StripeWebhookView.as_view()),
        name="stripe-webhook-no-slash",
    ),
    path(
        "stripe/finish",
        csrf_exempt(views.CompletePaymentView.as_view()),
        name="complete_payment",
    ),
    path(
        "v0/pwyw/checkout",
        views.create_pwyw_checkout,
        name="pwyw_checkout",
    ),
    path(
        "pwyw/thanks",
        views.PwywThanksView.as_view(),
        name="pwyw_thanks",
    ),
    # DEFF_FETCH_URL_NAME: the encrypted file fields reverse this for .url.
    path("timbit/no-file/<path:path>", no_file_here, name="fake_fetch_url"),
    path("timbit/charts/", include(("charts.urls", "charts"), namespace="charts")),
    path("timbit/admin/", admin.site.urls),
    path("", include("django_prometheus.urls")),
    path(
        "timbit/help/",
        staff_member_required(staff_views.StaffDashboardView.as_view()),
        name="staff_dashboard",
    ),
    path(
        "timbit/help/evaluators/add",
        staff_member_required(evaluator_accounts.AddEvaluatorAccountView.as_view()),
        name="add_evaluator_account",
    ),
    path(
        "evaluators/login/",
        evaluator_accounts.EvaluatorLoginView.as_view(),
        name="evaluator_login",
    ),
    path(
        "timbit/help/status",
        staff_member_required(staff_views.AdminStatusView.as_view()),
        name="admin_status",
    ),
    path(
        "timbit/help/experiments",
        staff_member_required(staff_views.ExperimentsView.as_view()),
        name="staff_experiments",
    ),
    path(
        "timbit/help/integrations",
        staff_member_required(staff_views.IntegrationsView.as_view()),
        name="staff_integrations",
    ),
    path(
        "timbit/temporal",
        staff_member_required(staff_views.TemporalUIProxyView.as_view()),
        name="temporal_ui_root",
    ),
    re_path(
        r"^timbit/temporal/(?P<path>.*)$",
        staff_member_required(staff_views.TemporalUIProxyView.as_view()),
        name="temporal_ui",
    ),
    path(
        "timbit/help/model_query",
        staff_member_required(staff_views.AdminModelQueryView.as_view()),
        name="admin_model_query",
    ),
    path(
        "timbit/help/status/jev_test",
        staff_member_required(staff_views.AdminJevTestView.as_view()),
        name="admin_jev_test",
    ),
    path(
        "timbit/help/resend_stuck_fax",
        staff_member_required(staff_views.ResendStuckFaxView.as_view()),
        name="resend_stuck_fax",
    ),
    path(
        "timbit/help/followup_sched",
        staff_member_required(staff_views.ScheduleFollowUps.as_view()),
    ),
    path(
        "timbit/help/followup_sender_test",
        staff_member_required(staff_views.FollowUpEmailSenderView.as_view()),
    ),
    path(
        "timbit/help/thankyou_sender_test",
        staff_member_required(staff_views.ThankyouSenderView.as_view()),
    ),
    path(
        "timbit/help/followup_fax_test",
        staff_member_required(staff_views.FollowUpFaxSenderView.as_view()),
    ),
    path(
        "timbit/help/activate_pro",
        staff_member_required(staff_views.ActivateProUserView.as_view()),
        name="activate_pro",
    ),
    path(
        "timbit/help/enable_beta",
        staff_member_required(staff_views.EnableBetaForDomainView.as_view()),
        name="enable_beta",
    ),
    path(
        "timbit/help/send_mailing_list_mail",
        staff_member_required(staff_views.SendMailingListMailView.as_view()),
        name="send_mailing_list_mail",
    ),
    path(
        "timbit/help/send_interested_professional_mail",
        staff_member_required(staff_views.SendInterestedProfessionalMailView.as_view()),
        name="send_interested_professional_mail",
    ),
    path(
        "timbit/help/subscriber_cleanup",
        staff_member_required(staff_views.SubscriberCleanupView.as_view()),
        name="subscriber_cleanup",
    ),
    path(
        "timbit/help/unsent_emails",
        staff_member_required(staff_views.UnsentEmailsView.as_view()),
        name="unsent_emails",
    ),
    path(
        "timbit/help/insurance_companies",
        staff_member_required(staff_views.InsuranceCompanyNamesView.as_view()),
        name="insurance_company_names",
    ),
    path(
        "timbit/help/delete_user_data",
        staff_member_required(staff_views.AdminDeleteDataView.as_view()),
        name="admin_delete_user_data",
    ),
    path(
        "timbit/help/policy_documents/<uuid:pk>/text",
        staff_member_required(staff_views.PolicyDocumentTextView.as_view()),
        name="staff_policy_document_text",
    ),
    path(
        "timbit/help/policy_documents/<uuid:pk>/cleaned_text",
        staff_member_required(staff_views.PolicyDocumentCleanedTextView.as_view()),
        name="staff_policy_document_cleaned_text",
    ),
    path(
        "timbit/help/policy_documents/<uuid:pk>/download",
        staff_member_required(staff_views.PolicyDocumentDownloadView.as_view()),
        name="staff_policy_document_download",
    ),
    path(
        "timbit/help/plan_document_corpus/<int:pk>/text",
        staff_member_required(staff_views.PublicPlanDocumentTextView.as_view()),
        name="staff_plan_document_corpus_text",
    ),
    path(
        "timbit/help/model_usage",
        staff_member_required(staff_views.ModelUsageDashboardView.as_view()),
        name="model_usage_dashboard",
    ),
    path(
        "timbit/help/appeal_outcomes",
        staff_member_required(appeal_outcomes.AppealOutcomesView.as_view()),
        name="appeal_outcomes",
    ),
    path(
        "timbit/help/plan_documents",
        staff_member_required(staff_views.PlanDocumentsDashboardView.as_view()),
        name="plan_documents_dashboard",
    ),
    path(
        "timbit/help/insurer_scoreboard",
        staff_member_required(staff_views.InsurerScoreboardView.as_view()),
        name="insurer_scoreboard",
    ),
    path(
        "timbit/help/bullshit_denials",
        staff_member_required(staff_views.BullshitDenialsView.as_view()),
        name="bullshit_denials",
    ),
    path(
        "timbit/help/storage",
        staff_member_required(staff_views.StorageHealthView.as_view()),
        name="storage_health",
    ),
    path(
        "timbit/help/model_backends",
        staff_member_required(staff_views.ModelBackendStatusView.as_view()),
        name="model_backend_status",
    ),
    path(
        "timbit/help/proconnector",
        staff_member_required(staff_views.ProConnectorProcessView.as_view()),
        name="proconnector_process",
    ),
    path(
        "timbit/help/proconnector/<int:pro_id>/letter",
        staff_member_required(staff_views.ProConnectorLetterView.as_view()),
        name="proconnector_letter",
    ),
    path(
        "timbit/help/proconnector/<int:pro_id>/intro",
        staff_member_required(staff_views.ProConnectorQuickIntroView.as_view()),
        name="proconnector_quick_intro",
    ),
    path(
        "timbit/help/pro_signup/<int:pro_id>/<slug:action>",
        staff_member_required(staff_views.ProSignupActionView.as_view()),
        name="pro_signup_action",
    ),
    path(
        "timbit/help/proconnector_extract.csv",
        staff_member_required(staff_views.ProConnectorExtractCSVView.as_view()),
        name="proconnector_extract_csv",
    ),
    # Letter review (letter_review.py): staff label eval letters, blind.
    path(
        "timbit/help/letter_review/",
        staff_member_required(staff_views.LetterReviewIndexView.as_view()),
        name="letter_review_index",
    ),
    path(
        "timbit/help/letter_review/<int:packet_id>/next",
        staff_member_required(staff_views.LetterReviewNextView.as_view()),
        name="letter_review_next",
    ),
    path(
        "timbit/help/letter_review/<int:packet_id>/done",
        staff_member_required(staff_views.LetterReviewDoneView.as_view()),
        name="letter_review_done",
    ),
    path(
        "timbit/help/letter_review/<int:packet_id>/break",
        staff_member_required(staff_views.LetterReviewBreakView.as_view()),
        name="letter_review_break",
    ),
    path(
        "timbit/help/letter_review/<int:packet_id>/mine",
        staff_member_required(staff_views.LetterReviewMineView.as_view()),
        name="letter_review_mine",
    ),
    path(
        "timbit/help/letter_review/<int:packet_id>/item/<slug:slug>",
        staff_member_required(staff_views.LetterReviewItemView.as_view()),
        name="letter_review_item",
    ),
    path(
        "timbit/help/letter_review/<int:packet_id>/labels.json",
        staff_member_required(staff_views.LetterReviewExportView.as_view()),
        name="letter_review_export",
    ),
    # Authentication
    path("v0/auth/", include("fhi_users.urls")),
    # stripe integration (TODO webhooks go here)
    # These are links we e-mail people so might have some extra junk.
    # So if there's an extra / or . at the end we ignore it.
    path(
        "v0/followup/<uuid:uuid>/<slug:hashed_email>/<slug:follow_up_semi_sekret>",
        views.FollowUpView.as_view(),
        name="followup",
    ),
    path(
        "v0/followup/<uuid:uuid>/<slug:hashed_email>/<slug:follow_up_semi_sekret>.",
        views.FollowUpView.as_view(),
        name="followup-with-a-period",
    ),
    path(
        "v0/followup/<uuid:uuid>/<slug:hashed_email>/<slug:follow_up_semi_sekret>/",
        views.FollowUpView.as_view(),
        name="followup-with-trailing-slash",
    ),
    # Unsubscribe from mailing list
    path(
        "v0/unsubscribe/<slug:token>",
        views.UnsubscribeView.as_view(),
        name="unsubscribe",
    ),
    # Fax follow up. The address in the email redirects to the page, whose
    # address carries no ids (fax_views.FaxFollowUpLinkView).
    # So if there's an extra / or . at the end we ignore it.
    path(
        "v0/faxfollowup/<uuid:uuid>/<slug:hashed_email>",
        fax_views.FaxFollowUpLinkView.as_view(),
        name="fax-followup",
    ),
    path(
        "v0/faxfollowup/<uuid:uuid>/<slug:hashed_email>.",
        fax_views.FaxFollowUpLinkView.as_view(),
        name="fax-followup-with-a-period",
    ),
    path(
        "v0/faxfollowup/<uuid:uuid>/<slug:hashed_email>/",
        fax_views.FaxFollowUpLinkView.as_view(),
        name="fax-followup-with-trailing-slash",
    ),
    path(
        "v0/faxfollowup",
        fax_views.FaxFollowUpView.as_view(),
        name="fax-followup-page",
    ),
    # Stripe's success_url for a fax payment: sends the fax, then redirects
    # to the sent page, whose address carries no ids.
    path(
        "v0/sendfax/<uuid:uuid>/<slug:hashed_email>/",
        fax_views.SendFaxView.as_view(),
        name="sendfaxview",
    ),
    path(
        "v0/sendfax/sent",
        fax_views.FaxSentView.as_view(),
        name="fax-sent",
    ),
    # Fax a PDF the person already has, with no appeal flow before it.
    path(
        "v0/fax",
        fax_views.DirectFaxView.as_view(),
        name="direct-fax",
    ),
    path(
        "v0/fax/sent",
        fax_views.DirectFaxSentView.as_view(),
        name="direct-fax-sent",
    ),
    path(
        "v0/stagefax",
        fax_views.StageFaxView.as_view(),
        name="stagefaxview",
    ),
    # Stripe's cancel_url for a fax payment: back to the letter.
    path(
        "v0/stagefax/cancelled",
        fax_views.FaxPaymentCancelledView.as_view(),
        name="fax_payment_cancelled",
    ),
    # Fight Paperwork's appeal PDF; FHI builds the letter PDF in the browser.
    path(
        "v0/appeal/<uuid:appeal_uuid>/appeal.pdf",
        fight_paperwork_only(views.AppealFileView.as_view()),
        name="appeal_file_view",
    ),
    path(
        "process",
        sensitive_post_parameters("email")(views.InitialProcessView.as_view()),
        name="process",
    ),
    path(
        "v0/combined_collected_view",
        sensitive_post_parameters("email")(views.DenialCollectedView.as_view()),
        name="dvc",
    ),
    path("v0/plan_documents", views.PlanDocumentsView.as_view(), name="hh"),
    path("v0/categorize", views.EntityExtractView.as_view(), name="eev"),
    path(
        "categorize_review",
        sensitive_post_parameters("email")(views.CategorizeReview.as_view()),
        name="categorize_review",
    ),
    path(
        "server_side_ocr",
        sensitive_post_parameters("email")(views.OCRView.as_view()),
        name="server_side_ocr",
    ),
    # Where an AI assistant's prepare_appeal link lands (the code rides after
    # "#", so it never reaches this server in the URL). Always routed so
    # reverse() works; 404 unless both MCP flags are on, checked per request.
    # A trailing slash added to the link is served here too: the site's
    # ordinary 404 page would run the analytics tags with the code still in
    # the address bar. reverse() gives the form without the slash.
    re_path(
        r"^from-your-assistant/?$",
        assistant_handoff_views.AssistantHandoffView.as_view(),
        name="assistant_handoff",
    ),
    # The terms page's buttons, under the handoff page's path so the
    # browser's binder cookie comes with them (assistant_terms_views.py).
    path(
        "from-your-assistant/agree",
        assistant_terms_views.AssistantAgreeView.as_view(),
        name="assistant_agree",
    ),
    # The emailed link back to an assistant's letters; its token rides
    # after "#" (assistant_continue.py).
    path(
        "your-appeal-letters",
        assistant_terms_views.AssistantContinueView.as_view(),
        name="assistant_continue",
    ),
    path(
        "about-us",
        views.AboutView.as_view(),
        name="about",
    ),
    # Search engines found /about and /about/ linked from elsewhere.
    re_path(r"^about/?$", RedirectView.as_view(pattern_name="about", permanent=True)),
    path(
        "about-ai",
        views.AboutAIView.as_view(),
        name="about-ai",
    ),
    path(
        "how-to-help",
        views.HowToHelpView.as_view(),
        name="how-to-help",
    ),
    path(
        "ai-assistants",
        views.AiAssistantsView.as_view(),
        name="ai-assistants",
    ),
    path(
        "coverage-changes",
        views.CoverageChangesView.as_view(),
        name="coverage-changes",
    ),
    # The yearly guide keeps one address with no year in it, so links and
    # search ranking carry over from year to year; the page says which year
    # it covers. The old yearly address lands on it.
    path(
        "preparing-for-2026",
        RedirectView.as_view(pattern_name="coverage-changes", permanent=True),
        name="preparing-2026",
    ),
    # Next year's prices, at an address with no year in it, like the guide.
    path(
        "coverage-costs",
        views.CoverageCostsView.as_view(),
        name="coverage-costs",
    ),
    # Who owns care: published estimates and Medicare's ownership files.
    path(
        "who-owns-your-care",
        views.WhoOwnsCareView.as_view(),
        name="who-owns-care",
    ),
    path(
        "private-equity-in-health-care",
        views.PrivateEquityView.as_view(),
        name="private-equity",
    ),
    # Insurance navigation (very early): staying in network before care, and
    # letters for when the network fails you. Always routed, but 404 unless
    # AVOIDING_THE_BILLS_PAGE_ENABLED is on (Dev/Test).
    path(
        "avoiding-the-bills",
        views.AvoidingTheBillsView.as_view(),
        name="avoiding-the-bills",
    ),
    path(
        "turning-26",
        views.Turning26View.as_view(),
        name="turning-26",
    ),
    # Experimental page: always routed so reverse() works everywhere, but the
    # view serves 404 unless MEDICAID_ELIGIBILITY_PAGE_ENABLED is on (checked
    # per-request, like FIGHT_PAPERWORK_ENABLED).
    path(
        "medicaid-eligibility",
        views.MedicaidEligibilityView.as_view(),
        name="medicaid-eligibility",
    ),
    # Public-data trends page: routed always, 404 until DENIAL_WATCH_PAGE_ENABLED.
    path(
        "denial-watch",
        views.DenialWatchView.as_view(),
        name="denial-watch",
    ),
    # Denial Watch's open enrollment page, on the same flag.
    path(
        "open-enrollment",
        views.OpenEnrollmentView.as_view(),
        name="open-enrollment",
    ),
    path(
        "as-seen-on-pbs",
        views.PBSNewsHourView.as_view(),
        name="pbs-newshour",
    ),
    path(
        "media-references",
        views.MediaReferencesView.as_view(),
        name="media-references",
    ),
    # Accept the conventional trailing-slash spelling too. APPEND_SLASH only
    # redirects in the opposite direction (slashless -> slash), so without an
    # explicit alias links to /media-references/ end in a 404.
    path(
        "media-references/",
        RedirectView.as_view(
            pattern_name="media-references",
            permanent=True,
            # Press links are exactly the kind that carry utm_* params;
            # don't strip them on the redirect.
            query_string=True,
        ),
        name="media-references-trailing-slash",
    ),
    path(
        "bingo",
        views.BingoView.as_view(),
        name="bingo",
    ),
    path(
        "other-resources",
        sensitive_post_parameters("email")(views.OtherResourcesView.as_view()),
        name="other-resources",
    ),
    path(
        "blog/",
        views.BlogView.as_view(),
        name="blog",
    ),
    # Before the post route, which would otherwise take "feed" as a slug.
    path(
        "blog/feed/",
        cache_control(public=True, max_age=1800)(BlogFeed()),
        name="blog-feed",
    ),
    # The MRI post's old address, still linked from outside.
    path(
        "blog/imaging-access-cd-mri-2025/",
        RedirectView.as_view(url="/blog/250806-mri-digital-cd-access/", permanent=True),
    ),
    path(
        "blog/<slug:slug>/",
        views.BlogPostView.as_view(),
        name="blog-post",
    ),
    path(
        "faq/",
        views.FAQView.as_view(),
        name="faq",
    ),
    path(
        "faq/medicaid/",
        views.MedicaidFAQView.as_view(),
        name="medicaid-faq",
    ),
    path(
        "faq/smtp-domain/",
        views.SMTPDomainFAQView.as_view(),
        name="smtp-domain-faq",
    ),
    path(
        "denial-language/",
        views.DenialLanguageLibraryView.as_view(),
        name="denial-language-library",
    ),
    path(
        "state-help/",
        views.StateHelpIndexView.as_view(),
        name="state_help_index",
    ),
    path(
        "state-help/<slug:slug>/",
        views.StateHelpView.as_view(),
        name="state_help",
    ),
    # Bare, not wrapped in cache decorators: StaticIshView does the caching
    # in as_view so urls.py stays free of per-route decorator stacks.
    path(
        "glossary/",
        views.GlossaryIndexView.as_view(),
        name="glossary_index",
    ),
    path(
        "glossary/<slug:slug>/",
        views.GlossaryView.as_view(),
        name="glossary_term",
    ),
    path("pro_version", views.ProVersionView.as_view(), name="pro_version"),
    # Cross-origin classic-form intake for the interested-professional lead form
    # hosted on the static site (fightpaperwork.com). csrf_exempt because that
    # page can't obtain a CSRF token; a hidden honeypot field guards it instead.
    path(
        "pro_version_signup",
        csrf_exempt(views.ExternalProSignupView.as_view()),
        name="pro_version_external_signup",
    ),
    path(
        "professionals/patient-access",
        views.PatientAccessView.as_view(),
        name="patient_access",
    ),
    path(
        "pro_version_thankyou",
        csrf_exempt(views.ProVersionThankYouView.as_view()),
        name="pro_version_thankyou",
    ),
    # Where the "you left before finishing" email lands. The first takes the
    # token out of the address bar; the second asks for the email address
    # the case was started with (intake_resume has the design).
    path(
        "continue/<str:token>",
        intake_resume_views.IntakeResumeLinkView.as_view(),
        name="intake_resume_link",
    ),
    path(
        "continue",
        intake_resume_views.IntakeResumeView.as_view(),
        name="intake_resume",
    ),
    path("share_denial", views.ShareDenialView.as_view(), name="share_denial"),
    path("share_appeal", views.ShareAppealView.as_view(), name="share_appeal"),
    # Public, unauthenticated start of delete-data flow (email + captcha).
    path("remove_data", views.RemoveDataView.as_view(), name="remove_data"),
    # Public, unauthenticated confirmation endpoint (GET confirm page, POST executes deletion).
    path(
        "confirm-delete",
        views.ConfirmDeleteDataView.as_view(),
        name="confirm_delete_data",
    ),
    path(
        "tos",
        views.TermsOfServiceView.as_view(),
        name="tos",
    ),
    path(
        "privacy_policy",
        views.PrivacyPolicyView.as_view(),
        name="privacy_policy",
    ),
    path(
        "mhmda",
        views.MHMDAView.as_view(),
        name="mhmda",
    ),
    path(
        "find_next_steps_loading",
        sensitive_post_parameters("email")(views.FindNextStepsLoading.as_view()),
        name="find_next_steps_loading",
    ),
    path(
        "find_next_steps",
        sensitive_post_parameters("email")(views.FindNextSteps.as_view()),
        name="find_next_steps",
    ),
    path(
        "generate_appeal",
        sensitive_post_parameters("email")(views.GenerateAppeal.as_view()),
        name="generate_appeal",
    ),
    path(
        "generate_appeal_loading",
        sensitive_post_parameters("email")(views.GenerateAppealLoading.as_view()),
        name="generate_appeal_loading",
    ),
    path(
        "choose_appeal",
        sensitive_post_parameters("email")(views.ChooseAppeal.as_view()),
        name="choose_appeal",
    ),
    path(
        "escalation_packet",
        sensitive_post_parameters("email", "semi_sekret")(
            views.GenerateEscalationPacket.as_view()
        ),
        name="escalation_packet",
    ),
    path(
        "choose_escalation_letter",
        sensitive_post_parameters("email", "semi_sekret", "letter_text")(
            views.ChooseEscalationLetter.as_view()
        ),
        name="choose_escalation_letter",
    ),
    path(
        "contact",
        views.ContactView.as_view(),
        name="contact",
    ),
    path(
        "sitemap.xml",
        cache_control(public=True)(cache_page(60 * 60 * 24)(sitemap_view)),
        name="django.contrib.sitemaps.views.sitemap",
    ),
    path(
        "favicon.ico",
        # Every browser asks for this path unprompted; send it the small icon.
        RedirectView.as_view(
            url=staticfiles_storage.url("images/favicon-optimized.ico")
        ),
    ),
    # Agent-readable site (llms.txt v2): the index, robots.txt at the root
    # where crawlers look, and a markdown twin of every eligible public page
    # at <page>.md. See agent_docs.py for what "eligible" means.
    path("llms.txt", agent_docs.llms_txt_view, name="llms_txt"),
    path("robots.txt", agent_docs.robots_txt_view, name="robots_txt"),
    # Where the X-Warning header sends would-be pen testers; logs and emails.
    path(
        pen_test_permission.EVIL_ROBOT_ID_PATH.lstrip("/"),
        pen_test_permission.evil_robot_id_view,
        name="evil_robot_id",
    ),
    re_path(
        r"^(?!static/)(?P<path>[A-Za-z0-9_/-]*)\.md$",
        agent_docs.MarkdownTwinView.as_view(),
        name="markdown_twin",
    ),
]

# Don't break people already in the flow but "drain" the people by replacing scan & index w/ BRB view.
if os.getenv("BRB") == "BRB":
    urlpatterns += [
        path(r"", views.BRB.as_view(), name="root"),
    ]
else:
    urlpatterns += [
        path(
            "",
            views.IndexView.as_view(),
            name="root",
        )
    ]

# For people in flow
urlpatterns += [
    path(
        "scan",
        sensitive_post_parameters("email")(views.InitialProcessView.as_view()),
        name="scan",
    ),
    path(
        "chat",
        sensitive_post_parameters()(views.chat_interface_view),
        name="chat",
    ),
    path(
        "chat/",
        sensitive_post_parameters()(views.chat_interface_view),
        name="chat-alt",
    ),
    path(
        "chat-consent",
        sensitive_post_parameters()(views.ChatUserConsentView.as_view()),
        name="chat_consent",
    ),
    path(
        "chooser/",
        views.ChooserView.as_view(),
        name="chooser",
    ),
    # The OpenAI-compatible endpoint a HumanJudge arena calls for our
    # models' appeal letters (humanjudge_arena); 404 unless
    # HUMAN_JUDGE_OAI_CALLBACK is set.
    path(
        "ziggy/humanjudge/v1/models",
        humanjudge_arena_views.models_view,
        name="humanjudge_arena_models",
    ),
    path(
        "ziggy/humanjudge/v1/chat/completions",
        humanjudge_arena_views.chat_completions_view,
        name="humanjudge_arena_chat_completions",
    ),
    # Paid Arena reviewers hired through RentAHuman (paid_reviews.py): the
    # join link in a bounty, and the signed events RentAHuman sends.
    path(
        "chooser/paid/webhook/rentahuman/",
        csrf_exempt(paid_reviews.RentAHumanWebhookView.as_view()),
        name="rentahuman_webhook",
    ),
    path(
        "chooser/paid/<str:join_token>/",
        paid_reviews.PaidReviewJoinView.as_view(),
        name="paid_review_join",
    ),
    # Public, synthetic-only rankings from the chooser's votes, plus the
    # most-appealed conditions and treatments (public_rankings.py).
    path(
        "chooser/rankings/",
        public_rankings.ChooserRankingsView.as_view(),
        name="chooser_rankings",
    ),
    path("cookies/", include("cookie_consent.urls")),
    # Microsites - condition-specific landing pages
    path(
        "microsite/<slug:slug>/",
        views.MicrositeView.as_view(),
        name="microsite",
    ),
    # Microsite directory - lists all microsites for organic crawlers
    path(
        "treatments/",
        views.MicrositeDirectoryView.as_view(),
        name="microsite_directory",
    ),
    # Explain my Denial page
    path(
        "explain-denial",
        views.ExplainDenialView.as_view(),
        name="explain_denial",
    ),
    # Understand my Policy page
    path(
        "understand-policy",
        sensitive_post_parameters(
            "email", "first_name", "last_name", "user_question", "policy_document"
        )(views.UnderstandPolicyView.as_view()),
        name="understand_policy",
    ),
    # Share your plan documents (for research; the upload only stores them)
    path(
        "share-plan-documents",
        sensitive_post_parameters(
            "email",
            "insurer_name",
            "employer_name",
            "premium_amount",
            "premium_period",
            "who_is_covered",
            "plan_documents",
            "plan_links",
        )(views.SharePlanDocumentsView.as_view()),
        name="share_plan_documents",
    ),
    path(
        "share-plan-documents/remind",
        sensitive_post_parameters("reminder-email")(
            views.PlanDocumentsReminderView.as_view()
        ),
        name="share_plan_documents_reminder",
    ),
]


urlpatterns += staticfiles_urlpatterns()

# Serve static files in development
if settings.DEBUG:
    # Serve files from the app static dir in development
    if settings.STATIC_URL:
        urlpatterns += static(
            settings.STATIC_URL, document_root=settings.APP_STATIC_DIR
        )
    if settings.MEDIA_URL:
        urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

# The default error views, wrapped so that an error page rendered off the
# request's thread, which is where Django puts a routing 404 under ASGI,
# closes the database connection it opens there. See error_views.
handler400 = "fighthealthinsurance.error_views.bad_request"
handler403 = "fighthealthinsurance.error_views.permission_denied"
handler404 = "fighthealthinsurance.error_views.page_not_found"
handler500 = "fighthealthinsurance.error_views.server_error"
