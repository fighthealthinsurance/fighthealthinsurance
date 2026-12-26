import json
import os
from collections import Counter
from functools import wraps

from django.http import HttpResponse, HttpResponseForbidden, StreamingHttpResponse
from django.shortcuts import render
from django.views import View
from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Count, Exists, IntegerField, Max, Min, OuterRef, Q
from django.db.models.functions import Cast
from django.db.utils import NotSupportedError
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta

from fighthealthinsurance.condition_rankings import eligible_denials
from fighthealthinsurance.constants import TEST_ACCOUNT_EMAILS
from fighthealthinsurance.models import (
    Appeal,
    Denial,
    DenialQA,
    GenericQuestionGeneration,
    InterestedProfessional,
    OngoingChat,
    ProposedAppeal,
    PubMedArticleSummarized,
    ChooserTask,
    ChooserVote,
)
from fhi_users.models import ProfessionalDomainRelation
from bokeh.plotting import figure
from bokeh.embed import components
from bokeh.models import ColumnDataSource
import pandas as pd
import csv
from loguru import logger


def export_enabled_required(view_func):
    """Decorator that gates export views behind the EXPORT_ENABLED=1 env var."""

    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if os.environ.get("EXPORT_ENABLED") != "1":
            return HttpResponseForbidden("Exports are not enabled.")
        return view_func(request, *args, **kwargs)

    return wrapper


def _get_excluded_hashed_emails():
    """Return hashed test emails to exclude from exports."""
    return [Denial.get_hashed_email(e) for e in TEST_ACCOUNT_EMAILS]


def _non_pro_unflagged_denials():
    """Return base Denial queryset excluding pro users, flagged, and test
    emails: the one base every de-identified or public aggregate shares
    (condition_rankings.eligible_denials)."""
    return eligible_denials()


def _get_verified_or_raw(denial, field):
    """Return verified_{field} if set, else {field}."""
    return getattr(denial, f"verified_{field}") or getattr(denial, field)


def _interested_professionals_excluding_test_emails():
    """Return base InterestedProfessional queryset with test emails excluded."""
    return InterestedProfessional.objects.exclude(
        Q(email="farts@farts.com") | Q(email="holden@pigscanfly.ca")
    )


def _make_jsonl_export_view(generator_func, filename):
    """Create a staff-only, export-gated streaming JSONL view."""

    @staff_member_required
    @export_enabled_required
    def view(request):
        response = StreamingHttpResponse(
            streaming_content=generator_func(),
            content_type="application/x-ndjson",
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    view.__name__ = generator_func.__name__.replace("generate_", "").replace(
        "_lines", "_export"
    )
    view.__qualname__ = view.__name__
    return view


class BaseEmailsWithRawEmailCSV(View):
    """Base class for views that export email addresses from denials where raw_email is not null."""

    def get_queryset(self):
        """To be implemented by subclasses to filter the queryset."""
        raise NotImplementedError("Subclasses must implement get_queryset method")

    def get_filename(self):
        """Return the filename for the CSV download."""
        raise NotImplementedError("Subclasses must implement get_filename method")

    def get(self, request):
        """Handle the request and return a CSV response."""
        denials_qs = self.get_queryset()

        # Exclude test emails
        hashed_farts = Denial.get_hashed_email("farts@farts.com")
        hashed_pcf = Denial.get_hashed_email("holden@pigscanfly.ca")
        denials_qs = denials_qs.exclude(
            Q(hashed_email=hashed_farts) | Q(hashed_email=hashed_pcf)
        )

        # Exclude professional denials
        denials_qs = denials_qs.filter(
            Q(creating_professional__isnull=True)
            & Q(primary_professional__isnull=True)
            & Q(domain__isnull=True)
        )

        # Get distinct raw_email values (exclude those that don't have a valid email)
        denials_qs = (
            denials_qs.filter(raw_email__contains="@")
            .values("raw_email", "date")
            .distinct("raw_email")
        )

        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = (
            f'attachment; filename="{self.get_filename()}"'
        )

        writer = csv.writer(response)
        writer.writerow(["Email", "Date"])

        for denial in denials_qs:
            writer.writerow(
                [
                    denial["raw_email"],
                    denial["date"].strftime("%Y-%m-%d"),
                ]
            )

        return response


class OlderThanTwoWeeksEmailsCSV(BaseEmailsWithRawEmailCSV):
    """Export unique emails from denials that are older than two weeks."""

    def get_queryset(self):
        two_weeks_ago = timezone.now().date() - timedelta(days=14)
        return (
            Denial.objects.filter(raw_email__isnull=False, date__lt=two_weeks_ago)
            .order_by("raw_email", "date")
            .distinct("raw_email")
        )

    def get_filename(self):
        return "emails_older_than_two_weeks.csv"


class LastTwoWeeksEmailsCSV(BaseEmailsWithRawEmailCSV):
    """Export unique emails from denials from the last two weeks."""

    def get_queryset(self):
        two_weeks_ago = timezone.now().date() - timedelta(days=14)
        return (
            Denial.objects.filter(raw_email__isnull=False, date__gte=two_weeks_ago)
            .order_by("raw_email", "date")
            .distinct("raw_email")
        )

    def get_filename(self):
        return "emails_last_two_weeks.csv"


@staff_member_required
def signup_abandonment_chart(request):
    """
    Chart showing professional signups that were abandoned: people who started
    the registration flow but where neither the professional nor the domain was
    ever activated. Includes location breakdown (state/city) and a daily trend.
    """
    inactive_relations = (
        ProfessionalDomainRelation.objects.filter(
            professional__active=False, domain__active=False
        )
        .select_related("professional__user", "domain")
        .order_by("professional__user__date_joined")
    )

    rows = []
    for relation in inactive_relations:
        prof = relation.professional
        domain = relation.domain
        email = prof.user.email if prof.user else ""
        # Skip test/seed accounts.
        if email in ("farts@farts.com", "holden@pigscanfly.ca"):
            continue

        date_joined = prof.user.date_joined if prof.user else None
        rows.append(
            {
                "email": email,
                "state": (domain.state or "Unknown").strip() or "Unknown",
                "city": (domain.city or "Unknown").strip() or "Unknown",
                "zipcode": (domain.zipcode or "").strip(),
                "country": (domain.country or "").strip(),
                "date_joined": date_joined,
            }
        )

    if not rows:
        return HttpResponse(
            "No abandoned signup data available.", content_type="text/plain"
        )

    df = pd.DataFrame(rows)

    # Chart 1: by state (bar chart of where abandoned signups are from).
    state_counts = (
        df.groupby("state")
        .size()
        .reset_index(name="count")
        .sort_values("count", ascending=False)
    )
    state_source = ColumnDataSource(state_counts)
    p_state = figure(
        title="Abandoned Signups by State",
        x_range=state_counts["state"].tolist(),
        height=420,
        width=820,
        toolbar_location="right",
        tools="hover,pan,box_zoom,reset,save",
        tooltips=[("State", "@state"), ("Count", "@count")],
    )
    p_state.vbar(
        x="state",
        top="count",
        width=0.8,
        source=state_source,
        color="steelblue",
        line_color="white",
    )
    p_state.xaxis.major_label_orientation = 3.14 / 4
    p_state.xgrid.grid_line_color = None
    p_state.y_range.start = 0
    p_state.xaxis.axis_label = "State"
    p_state.yaxis.axis_label = "Number of Abandoned Signups"

    # Chart 2: top cities (limited to 15, rest grouped as "Other").
    city_counts_full = (
        df.groupby(["state", "city"])
        .size()
        .reset_index(name="count")
        .sort_values("count", ascending=False)
    )
    city_counts_full["label"] = (
        city_counts_full["city"] + ", " + city_counts_full["state"]
    )
    top_n = 15
    if len(city_counts_full) > top_n:
        top_cities = city_counts_full.iloc[:top_n].copy()
        other_count = int(city_counts_full.iloc[top_n:]["count"].sum())
        top_cities = pd.concat(
            [
                top_cities[["label", "count"]],
                pd.DataFrame({"label": ["Other"], "count": [other_count]}),
            ],
            ignore_index=True,
        )
    else:
        top_cities = city_counts_full[["label", "count"]].copy()

    city_source = ColumnDataSource(top_cities)
    p_city = figure(
        title="Abandoned Signups by City (Top 15)",
        x_range=top_cities["label"].tolist(),
        height=420,
        width=820,
        toolbar_location="right",
        tools="hover,pan,box_zoom,reset,save",
        tooltips=[("Location", "@label"), ("Count", "@count")],
    )
    p_city.vbar(
        x="label",
        top="count",
        width=0.8,
        source=city_source,
        color="darkorange",
        line_color="white",
    )
    p_city.xaxis.major_label_orientation = 3.14 / 4
    p_city.xgrid.grid_line_color = None
    p_city.y_range.start = 0
    p_city.xaxis.axis_label = "City, State"
    p_city.yaxis.axis_label = "Number of Abandoned Signups"

    # Chart 3: by day (when did they abandon).
    df_dated = df.dropna(subset=["date_joined"]).copy()
    if not df_dated.empty:
        df_dated["day"] = pd.to_datetime(df_dated["date_joined"]).dt.normalize()
        by_day = (
            df_dated.groupby("day").size().reset_index(name="count").sort_values("day")
        )
        day_source = ColumnDataSource(by_day)
        p_day = figure(
            title="Abandoned Signups by Day",
            x_axis_type="datetime",
            height=420,
            width=820,
            toolbar_location="right",
            tools="hover,pan,box_zoom,reset,save",
            tooltips=[("Day", "@day{%F}"), ("Count", "@count")],
        )
        # The hover tool needs a datetime formatter for the @day field.
        from bokeh.models import HoverTool

        for tool in p_day.tools:
            if isinstance(tool, HoverTool):
                tool.formatters = {"@day": "datetime"}
        p_day.varea(
            x="day",
            y1=0,
            y2="count",
            source=day_source,
            color="firebrick",
        )
        p_day.line(x="day", y="count", source=day_source, color="firebrick")
        p_day.xaxis.axis_label = "Date"
        p_day.yaxis.axis_label = "Number of Abandoned Signups"
    else:
        p_day = None

    # Combine the figures vertically.
    from bokeh.layouts import column

    plots = [p_state, p_city]
    if p_day is not None:
        plots.append(p_day)
    layout = column(*plots)
    script, div = components(layout)

    # Build display DataFrames.
    state_html = state_counts.to_html(
        classes=["table", "table-striped", "table-hover"], index=False
    )
    city_html = city_counts_full[["state", "city", "count"]].to_html(
        classes=["table", "table-striped", "table-hover"], index=False
    )
    df_html = f"<h3>By State</h3>{state_html}<h3>By City</h3>{city_html}"

    total = len(df)
    unique_states = df["state"].nunique()
    unique_cities = df.groupby(["state", "city"]).ngroups
    totals_html = (
        f"<p>Total abandoned signups: {total}</p>"
        f"<p>Unique states: {unique_states}</p>"
        f"<p>Unique cities: {unique_cities}</p>"
    )

    return render(
        request,
        "bokeh.html",
        {
            "script": script,
            "div": div,
            "df_html": df_html,
            "totals_html": totals_html,
            "title": "Signup Abandonment Analysis",
        },
    )


@staff_member_required
def incomplete_signups_csv(request):
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="incomplete_signups.csv"'

    writer = csv.writer(response)
    writer.writerow(
        ["Provider Name", "Business Name", "Visible Phone", "Internal Phone", "Email"]
    )

    # Query ProfessionalDomainRelation for links between inactive professionals and inactive domains
    inactive_relations = ProfessionalDomainRelation.objects.filter(
        professional__active=False, domain__active=False
    ).select_related(
        "professional",
        "professional__user",
        "domain",
    )

    for relation in inactive_relations:
        prof = relation.professional
        domain = relation.domain
        email = prof.user.email if prof.user else "N/A"

        provider_name = prof.display_name
        if not provider_name:
            provider_name = prof.user.get_full_name() if prof.user else "N/A"

        business_name = domain.business_name if domain.business_name else ""
        # visible_phone_number is not nullable, so direct access is fine.
        visible_phone = domain.visible_phone_number
        internal_phone = (
            domain.internal_phone_number if domain.internal_phone_number else ""
        )

        writer.writerow(
            [provider_name, business_name, visible_phone, internal_phone, email]
        )

    return response


def generate_de_identified_lines(limit=None):
    """Yield JSONL lines of de-identified denial data."""
    safe_denials = Denial.objects.exclude(
        Q(hashed_email__in=_get_excluded_hashed_emails())
        | Q(manual_deidentified_denial="")
        | Q(manual_deidentified_denial__isnull=True)
    ).values(
        "denial_id",
        "manual_deidentified_denial",
        "manual_deidentified_ocr_cleaned_denial",
        "manual_deidentified_appeal",
        "manual_searchterm",
        "verified_procedure",
        "verified_diagnosis",
        "ml_citation_context",
        "generated_questions",
        "procedure",
        "diagnosis",
        "insurance_company",
        "appeal_fax_number",
    )
    if limit:
        safe_denials = safe_denials[0 : int(limit)]

    for record in safe_denials.iterator():
        yield json.dumps(record, default=str) + "\n"


@staff_member_required
@export_enabled_required
def de_identified_export(request):
    limit = request.GET.get("limit")
    response = StreamingHttpResponse(
        streaming_content=generate_de_identified_lines(limit=limit),
        content_type="application/x-ndjson",
    )
    response["Content-Disposition"] = 'attachment; filename="de_identified.jsonl"'
    return response


def generate_chooser_ranked_lines():
    """Yield task-level Arena preferences, including reviews with no winner."""
    tasks_with_votes = (
        ChooserTask.objects.filter(votes__isnull=False)
        .distinct()
        .prefetch_related("candidates")
    )

    # One pass over the votes for the counters: each vote's point goes to its
    # chosen candidate, splits between a tie, or goes nowhere when every draft
    # was rejected. Rationales are read one task at a time below so their free
    # text does not accumulate across the whole export.
    credit_by_task: dict[int, Counter] = {}
    ties_by_task: dict[int, Counter] = {}
    flags_by_task: dict[int, Counter] = {}
    all_bad_by_task: Counter = Counter()
    votes_by_task: Counter = Counter()
    for task_id, chosen_id, flagged_ids, tied_ids, all_bad in (
        ChooserVote.objects.filter(task__in=tasks_with_votes)
        .values_list(
            "task_id",
            "chosen_candidate_id",
            "flagged_candidate_ids",
            "tied_candidate_ids",
            "all_bad",
        )
        .iterator()
    ):
        votes_by_task[task_id] += 1
        if all_bad:
            all_bad_by_task[task_id] += 1
        shares = ChooserVote.shares(chosen_id, tied_ids)
        credit_by_task.setdefault(task_id, Counter()).update(shares)
        if len(shares) > 1:
            ties_by_task.setdefault(task_id, Counter()).update(shares.keys())
        if flagged_ids:
            flags_by_task.setdefault(task_id, Counter()).update(set(flagged_ids))

    for task in tasks_with_votes:
        review_feedback = [
            {
                "rationale": rationale,
                "all_bad": all_bad,
                "chosen_candidate_id": chosen_id,
                "tied_candidate_ids": tied_ids or [],
                "flagged_candidate_ids": flagged_ids or [],
            }
            for chosen_id, flagged_ids, tied_ids, all_bad, rationale in (
                ChooserVote.objects.filter(task=task)
                .exclude(rationale="")
                .values_list(
                    "chosen_candidate_id",
                    "flagged_candidate_ids",
                    "tied_candidate_ids",
                    "all_bad",
                    "rationale",
                )
                .iterator()
            )
        ]
        task_credit = credit_by_task.get(task.id, Counter())
        candidates_by_id = {c.id: c for c in task.candidates.all()}

        # The most-voted candidate; a dead heat goes to the lower index. An
        # all-bad-only task has no highest-ranked candidate to name.
        ranked = sorted(
            (cid for cid in task_credit if cid in candidates_by_id),
            key=lambda cid: (-task_credit[cid], candidates_by_id[cid].candidate_index),
        )
        chosen = candidates_by_id[ranked[0]] if ranked else None

        task_flags = flags_by_task.get(task.id, Counter())
        task_ties = ties_by_task.get(task.id, Counter())
        all_candidates = [
            {
                "id": c.id,
                "candidate_index": c.candidate_index,
                "kind": c.kind,
                "model_name": c.model_name,
                "synthesized": c.synthesized,
                # The model that combined the drafts, on a synthesized one.
                "synthesized_by": c.synthesized_by,
                "content": c.content,
                "metadata": c.metadata,
                "votes": ChooserVote.rounded_credit(task_credit.get(c.id, 0.0)),
                "tie_count": task_ties.get(c.id, 0),
                "flag_count": task_flags.get(c.id, 0),
            }
            for c in candidates_by_id.values()
            if c.is_active
        ]
        all_candidates.sort(key=lambda c: c["candidate_index"])

        record = {
            "task_id": task.id,
            "task_type": task.task_type,
            "context": task.context_json,
            "source": task.source,
            # How hard the case was to judge (chooser_complexity), 1 to 5;
            # null for a task scored by nobody yet.
            "complexity": task.complexity,
            # Why it stopped being served (chooser_settlement): clear_winner
            # or undecided; blank while it is still served.
            "settled_reason": task.settled_reason,
            # Which case pipeline wrote it (chooser_tasks), so votes on one
            # version can be told from votes on another.
            "case_version": task.case_version,
            "chosen_candidate": (
                {
                    "id": chosen.id,
                    "candidate_index": chosen.candidate_index,
                    "kind": chosen.kind,
                    "model_name": chosen.model_name,
                    "synthesized": chosen.synthesized,
                    "synthesized_by": chosen.synthesized_by,
                    "content": chosen.content,
                }
                if chosen
                else None
            ),
            "vote_count": (
                ChooserVote.rounded_credit(task_credit[chosen.id]) if chosen else 0
            ),
            "total_votes": votes_by_task[task.id],
            "all_bad_count": all_bad_by_task.get(task.id, 0),
            "review_feedback": review_feedback,
            # Jev's and fhi-local's generation-time picks, for staff analysis
            # only; the voter API never exposes this task metadata.
            "scorer_picks": task.scoring_json,
            "all_candidates": all_candidates,
        }
        yield json.dumps(record, default=str) + "\n"


def generate_denial_appeal_lines():
    """Yield JSONL lines of de-identified denial + chosen appeal pairs (non-pro only)."""
    has_chosen_proposed = Exists(
        ProposedAppeal.objects.filter(for_denial=OuterRef("pk"), chosen=True)
    )
    has_appeal = Exists(Appeal.objects.filter(for_denial=OuterRef("pk")))
    denials = (
        _non_pro_unflagged_denials()
        .filter(has_chosen_proposed | has_appeal)
        .prefetch_related("proposedappeal_set", "appeal_set", "denialqa_set")
    )

    for denial in denials:
        denial_text = denial.manual_deidentified_denial or denial.denial_text
        procedure = _get_verified_or_raw(denial, "procedure")
        diagnosis = _get_verified_or_raw(denial, "diagnosis")

        appeal_text = None
        # The context/shed level the chosen appeal was generated at (full /
        # tier1_shed / tier2_shed / speculative / synthesized / template), so
        # the training data records whether shed/speculative appeals are the
        # ones users pick. Resolved BEFORE the manual-de-identification branch:
        # de-identified text is still a chosen ProposedAppeal, just scrubbed, and
        # those curated rows are the highest-quality training subset -- exactly
        # where this signal matters most. Stays None only when the appeal genuinely
        # didn't come from a ProposedAppeal.
        chosen_proposed = next(
            (p for p in denial.proposedappeal_set.all() if p.chosen), None
        )
        appeal_context_level = (
            chosen_proposed.context_level if chosen_proposed else None
        )
        if denial.manual_deidentified_appeal:
            appeal_text = denial.manual_deidentified_appeal
        else:
            if chosen_proposed:
                appeal_text = chosen_proposed.appeal_text
            else:
                appeals = list(denial.appeal_set.all())
                if appeals:
                    appeal_text = appeals[0].appeal_text

        if not appeal_text:
            continue

        # Build Q&A from prefetched DenialQA records
        qa_pairs = []
        for qa in denial.denialqa_set.all():
            answer = qa.text_answer if qa.text_answer else qa.bool_answer
            if answer is not None:
                qa_pairs.append({"question": qa.question, "answer": answer})

        record = {
            "denial_id": str(denial.denial_id),
            "denial_text": denial_text,
            "procedure": procedure,
            "diagnosis": diagnosis,
            "insurance_company": denial.insurance_company,
            "appeal_text": appeal_text,
            "appeal_context_level": appeal_context_level,
            "references": denial.references,
            "generated_questions": denial.generated_questions,
            "qa_pairs": qa_pairs,
            "ml_citation_context": denial.ml_citation_context,
            "pubmed_context": denial.pubmed_context,
        }
        yield json.dumps(record, default=str) + "\n"


def generate_chat_lines():
    """Yield JSONL lines of de-identified chat histories (non-pro only)."""
    chats = (
        OngoingChat.objects.filter(
            professional_user__isnull=True,
            domain__isnull=True,
        )
        .exclude(chat_history__isnull=True)
        .exclude(chat_history=[])
        .exclude(hashed_email__in=_get_excluded_hashed_emails())
        .prefetch_related("appeals")
    )

    for chat in chats:
        appeal_texts = [a.appeal_text for a in chat.appeals.all() if a.appeal_text]
        record = {
            "chat_id": str(chat.id),
            "chat_history": chat.chat_history,
            "denied_item": chat.denied_item,
            "denied_reason": chat.denied_reason,
            "appeal_texts": appeal_texts,
        }
        yield json.dumps(record, default=str) + "\n"


@staff_member_required
def pro_signups_csv(request):
    interested_professionals_qs = (
        _interested_professionals_excluding_test_emails()
        .values(
            "email",
            "name",
            "address",
            "signup_date",
            "clicked_for_paid",
            "phone_number",
        )
        .order_by("signup_date")
    )
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="professional_signups.csv"'

    writer = csv.writer(response)
    writer.writerow(
        ["Email", "Name", "Address", "Signup Date", "Clicked For Paid", "Phone Number"]
    )

    for pro in interested_professionals_qs:
        writer.writerow(
            [
                pro["email"],
                pro["name"],
                pro["address"],
                pro["signup_date"].strftime("%Y-%m-%d"),
                "Yes" if pro["clicked_for_paid"] else "No",
                pro["phone_number"],
            ]
        )

    return response


@staff_member_required
def pro_signups_csv_single_lines(request):
    interested_professionals_qs = (
        _interested_professionals_excluding_test_emails()
        .values(
            "email",
            "name",
            "address",
            "signup_date",
            "clicked_for_paid",
            "phone_number",
        )
        .order_by("email", "signup_date")
        .distinct("email")
    )
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = (
        'attachment; filename="professional_signups_single_line.csv"'
    )

    writer = csv.writer(response)
    writer.writerow(
        ["Email", "Name", "Address", "Signup Date", "Clicked For Paid", "Phone Number"]
    )

    for pro in interested_professionals_qs:
        # Replace newlines with spaces in text fields
        writer.writerow(
            [
                pro["email"].replace("\n", ""),
                (
                    pro["name"].replace("\n", " ").replace("\r", " ")
                    if pro["name"]
                    else ""
                ),
                (
                    pro["address"].replace("\n", " ").replace("\r", " ")
                    if pro["address"]
                    else ""
                ),
                pro["signup_date"].strftime("%Y-%m-%d"),
                "Yes" if pro["clicked_for_paid"] else "No",
                (
                    pro["phone_number"].replace("\n", " ").replace("\r", " ")
                    if pro["phone_number"]
                    else ""
                ),
            ]
        )

    return response


def _unique_signups_per_day_df() -> "pd.DataFrame":
    """One row per (signup day, paid) with the count of professionals whose
    FIRST signup landed on that day.

    "Unique" means one per email across the whole table, which is what the
    cumulative chart claims to show: InterestedProfessional.email is not
    unique, so someone who submits the interest form on Monday and again on
    Wednesday has two rows and must count once, on Monday.

    Paid means paid on ANY of their signups. Taking the first row's flag
    instead made a conversion invisible: unpaid on Monday, paid on
    Wednesday, counted Unpaid forever (review).

    Aggregated in the database -- one row back per professional, not per
    signup (review). The SQL shape this used to try, ``.distinct("email")``
    then ``.annotate()``, cannot work on either backend: SQLite raises
    ``NotSupportedError`` for ``distinct(*fields)``, and Postgres raises
    ``NotImplementedError("annotate() + distinct(fields) is not
    implemented.")`` from the SQL compiler. The fallback only caught the
    first, so the staff charts 500'd on every load in production
    (PYTHON-DJANGO-00-J1).
    """
    per_professional = (
        _interested_professionals_excluding_test_emails()
        # Cleared so no default ordering widens the GROUP BY past email.
        .order_by()
        .values("email")
        .annotate(
            # Not "signup_date": an annotation may not shadow a model field.
            first_signup=Min("signup_date"),
            # Max over the flag as an integer: Postgres has no max(boolean).
            ever_paid=Max(Cast("clicked_for_paid", IntegerField())),
        )
        .values("first_signup", "ever_paid")
    )
    df = pd.DataFrame(list(per_professional))
    if df.empty:
        return df
    df["signup_date"] = df["first_signup"]
    df["clicked_for_paid"] = df["ever_paid"].astype(bool)
    return (
        df.groupby(["signup_date", "clicked_for_paid"]).size().reset_index(name="count")
    )


@staff_member_required
def signups_by_day(request):
    # Count unique email signups per day, separated by paid status.
    df = _unique_signups_per_day_df()

    logger.debug(f"Signup DataFrame: {len(df)} rows")
    if df.empty or "signup_date" not in df.columns:
        return HttpResponse("No signup data available.", content_type="text/plain")

    # Ensure signup_date is a datetime column
    df["signup_date"] = pd.to_datetime(df["signup_date"])

    # Pivot data: rows = signup_date, columns = paid (True/False), values = count
    df_pivot = df.pivot_table(
        index="signup_date", columns="clicked_for_paid", values="count", aggfunc="sum"
    ).fillna(0)

    # Rename columns dynamically
    df_pivot = df_pivot.rename(columns={True: "Paid", False: "Unpaid"})

    # Ensure both 'Paid' and 'Unpaid' columns exist
    for col in ["Paid", "Unpaid"]:
        if col not in df_pivot.columns:
            df_pivot[col] = 0  # Add missing column with zeros

    # Compute stacking (daily, not cumulative over time)
    df_pivot["unpaid_top"] = df_pivot["Unpaid"]
    df_pivot["paid_top"] = (
        df_pivot["Unpaid"] + df_pivot["Paid"]
    )  # Stack Paid on top of Unpaid

    # Prepare Bokeh data source
    source = ColumnDataSource(df_pivot)

    # Create a Bokeh plot
    p = figure(title="Daily Signups", x_axis_type="datetime")

    # Stacked area plot (not cumulative over time)
    p.varea(
        x="signup_date",
        y1=0,
        y2="unpaid_top",
        source=source,
        color="red",
        legend_label="Unpaid",
    )
    p.varea(
        x="signup_date",
        y1="unpaid_top",
        y2="paid_top",
        source=source,
        color="green",
        legend_label="Paid",
    )

    # Labels & legend
    p.legend.title = "Signup Type"
    p.xaxis.axis_label = "Date"
    p.yaxis.axis_label = "Number of Signups"

    # Generate Bokeh components
    script, div = components(p)

    df_html = df_pivot.to_html()
    totals_html = df_pivot.sum().to_frame().to_html()

    return render(
        request,
        "bokeh.html",
        {"script": script, "div": div, "df_html": df_html, "totals_html": totals_html},
    )


@staff_member_required
def sf_signups(request):
    pro_signups = (
        _interested_professionals_excluding_test_emails()
        .filter(
            Q(address__icontains="San Francisco")
            | Q(address__icontains="Daly City")
            | Q(address__icontains="Oakland")
            | Q(address__icontains="Berkeley")
            | Q(address__icontains="Millbrae")
            | Q(address__icontains="Burlingame")
            | Q(address__icontains="San Mateo")
            | Q(address__icontains="Belmont")
            | Q(address__icontains="Redwood City")
            | Q(address__icontains="North Fair Oaks")
            | Q(address__icontains="Atherton")
            | Q(address__icontains="Menlo Park")
            | Q(address__icontains="Palo Alto")
            | Q(address__icontains="Stanford")
            | Q(address__icontains="Woodside")
            | Q(address__icontains="941")
            | Q(address__icontains="SF, CA")
        )
        .order_by("signup_date")
    )
    return render(request, "basic_table_only.html", {"table": pro_signups})


@staff_member_required
def users_by_day(request):
    # Query to count users by day
    # Our "test" users are farts@farts.com & holden@pigscanfly.ca
    hashed_farts = Denial.get_hashed_email("farts@farts.com")
    hashed_pcf = Denial.get_hashed_email("holden@pigscanfly.ca")
    users_per_day = (
        Denial.objects.exclude(
            Q(hashed_email=hashed_farts) | Q(hashed_email=hashed_pcf)
        )
        .order_by("date")
        .values("date")
        .annotate(count=Count("hashed_email", distinct=True))
    )
    # Convert query results to a DataFrame
    df = pd.DataFrame(list(users_per_day))

    logger.debug(f"User DataFrame: {len(df)} rows")
    if df.empty:
        return HttpResponse("No user data available.", content_type="text/plain")

    # Ensure date is a datetime column
    df["date"] = pd.to_datetime(df["date"])
    df.set_index("date", inplace=True)

    # Prepare Bokeh data source
    source = ColumnDataSource(df)

    # Create a Bokeh plot
    p = figure(title="Daily Users", x_axis_type="datetime")

    # Stacked area plot (not cumulative over time)
    p.varea(
        x="date", y1=0, y2="count", source=source, color="red", legend_label="Users"
    )

    # Labels & legend
    p.legend.title = "Users"
    p.xaxis.axis_label = "Date"
    p.yaxis.axis_label = "Number of users"

    # Generate Bokeh components
    script, div = components(p)

    df_html = df.to_html()
    totals_html = df.sum().to_frame().to_html()

    return render(
        request,
        "bokeh.html",
        {"script": script, "div": div, "df_html": df_html, "totals_html": totals_html},
    )


def generate_questions_by_procedure_lines():
    """Yield JSONL lines of generated questions by procedure + diagnosis."""
    queryset = GenericQuestionGeneration.objects.all().order_by(
        "procedure", "diagnosis"
    )

    for row in queryset.iterator(chunk_size=200):
        record = {
            "procedure": row.procedure,
            "diagnosis": row.diagnosis,
            "generated_questions": row.generated_questions,
        }
        yield json.dumps(record, default=str) + "\n"


def generate_denial_questions_lines():
    """Yield JSONL lines of denial questions with answer status (non-pro only)."""
    denials = (
        _non_pro_unflagged_denials()
        .filter(generated_questions__isnull=False)
        .exclude(generated_questions=[])
    )

    # Batch-fetch all answered questions to avoid N+1 (uses subquery, not materialized IDs)
    answered_by_denial: dict[str, set[str]] = {}
    for denial_id, question in DenialQA.objects.filter(denial__in=denials).values_list(
        "denial_id", "question"
    ):
        answered_by_denial.setdefault(denial_id, set()).add(question)

    for denial in denials.iterator(chunk_size=100):
        if not denial.generated_questions:
            continue

        answered_questions = answered_by_denial.get(denial.denial_id, set())

        questions = []
        for question_text, default_answer in denial.generated_questions:
            questions.append(
                {
                    "question": question_text,
                    "default_answer": default_answer,
                    "was_answered": question_text in answered_questions,
                }
            )

        # Sort: answered first, then unanswered
        questions.sort(key=lambda q: (not q["was_answered"], q["question"]))

        procedure = _get_verified_or_raw(denial, "procedure")
        diagnosis = _get_verified_or_raw(denial, "diagnosis")

        record = {
            "denial_id": str(denial.denial_id),
            "procedure": procedure,
            "diagnosis": diagnosis,
            "questions": questions,
        }
        yield json.dumps(record, default=str) + "\n"


def generate_pubmed_article_lines():
    """Yield JSONL lines of summarized PubMed articles."""
    queryset = (
        PubMedArticleSummarized.objects.exclude(basic_summary__isnull=True)
        .exclude(basic_summary="")
        .values(
            "pmid",
            "doi",
            "query",
            "title",
            "abstract",
            "basic_summary",
            "says_effective",
            "publication_date",
            "article_url",
        )
    )

    for record in queryset.iterator(chunk_size=200):
        yield json.dumps(record, default=str) + "\n"


chooser_ranked_export = _make_jsonl_export_view(
    generate_chooser_ranked_lines, "chooser_ranked.jsonl"
)
denial_appeal_export = _make_jsonl_export_view(
    generate_denial_appeal_lines, "denial_appeal.jsonl"
)
chat_export = _make_jsonl_export_view(generate_chat_lines, "chat.jsonl")
questions_by_procedure_export = _make_jsonl_export_view(
    generate_questions_by_procedure_lines, "questions_by_procedure.jsonl"
)
denial_questions_export = _make_jsonl_export_view(
    generate_denial_questions_lines, "denial_questions.jsonl"
)
pubmed_article_export = _make_jsonl_export_view(
    generate_pubmed_article_lines, "pubmed_articles.jsonl"
)


def _denied_procedure_denials():
    """The denials both denied-procedures charts count."""
    return (
        Denial.objects.exclude(Q(hashed_email__in=_get_excluded_hashed_emails()))
        .exclude(Q(procedure__isnull=True) | Q(procedure=""))
        .order_by()
    )


@staff_member_required
def procedures_denied_chart(request):
    """
    Chart the count of each denied procedure as entered, grouped together only
    in a case-insensitive and space-insensitive way.
    """
    procedure_counts = Counter(
        " ".join(procedure.lower().split())
        for procedure in _denied_procedure_denials().values_list("procedure", flat=True)
    )
    return _render_procedures_denied(
        request,
        procedure_counts,
        version="as entered",
        other=("charts:procedures_denied_normalized_chart", "normalized"),
    )


@staff_member_required
def procedures_denied_normalized_chart(request):
    """
    Chart the count of each denied procedure by Denial.normalized_procedure,
    which the normalization backfill fills in (denied_item_normalization.py).
    """
    procedure_counts = Counter(
        _denied_procedure_denials().values_list("normalized_procedure", flat=True)
    )
    # A non-answer such as "unknown", or a denial newer than the last run.
    without = procedure_counts.pop(None, 0)
    return _render_procedures_denied(
        request,
        procedure_counts,
        version="normalized",
        other=("charts:procedures_denied_chart", "as entered"),
        note=(
            f"Denials left out, with no normalized procedure: {without} (the "
            "text names no procedure, or the backfill has not reached them yet)"
        ),
    )


def _render_procedures_denied(request, procedure_counts, *, version, other, note=""):
    """Render one version of the denied-procedures chart, with a link to the
    ``other`` one, given as (url name, label)."""
    # Convert to DataFrame for visualization
    df = pd.DataFrame(
        {
            "procedure": list(procedure_counts.keys()),
            "count": list(procedure_counts.values()),
        }
    )

    other_url, other_label = other
    context = {
        "title": f"Denied Procedures Analysis ({version})",
        "other_version_url": reverse(other_url),
        "other_version_label": other_label,
    }
    note_html = f"<p>{note}</p>" if note else ""

    if df.empty:
        context["totals_html"] = f"<p>No procedure data available.</p>{note_html}"
        return render(request, "bokeh.html", context)

    # Sort by count in descending order
    df = df.sort_values("count", ascending=False)

    # Limit to top 15 procedures for the chart and aggregate the rest
    top_n = 15
    if len(df) > top_n:
        top_df = df.iloc[:top_n].copy()
        other_count = df.iloc[top_n:]["count"].sum()
        top_df = pd.concat(
            [
                top_df,
                pd.DataFrame(
                    {"procedure": ["Other Procedures"], "count": [other_count]}
                ),
            ]
        )
        chart_df = top_df
    else:
        chart_df = df

    # Create a Bokeh figure
    p = figure(
        title=f"Most Commonly Denied Procedures ({version})",
        x_range=chart_df["procedure"].tolist(),
        height=500,
        width=800,
        toolbar_location="right",
        tools="hover,pan,box_zoom,reset,save",
        tooltips=[("Procedure", "@procedure"), ("Count", "@count")],
    )

    # Create bar plot
    source = ColumnDataSource(chart_df)
    p.vbar(
        x="procedure",
        top="count",
        width=0.8,
        source=source,
        color="firebrick",
        line_color="white",
    )

    # Customize the chart appearance
    p.xaxis.major_label_orientation = 3.14 / 4  # Rotate x-axis labels 45 degrees
    p.xgrid.grid_line_color = None
    p.y_range.start = 0
    p.xaxis.axis_label = "Procedures"
    p.yaxis.axis_label = "Number of Denials"

    # Generate Bokeh components
    script, div = components(p)

    # Generate HTML table for full data (not just what's in the chart)
    df_html = df.to_html(classes=["table", "table-striped", "table-hover"], index=False)

    # Calculate total number of procedures
    total_procedures = df["count"].sum()
    total_unique_procedures = len(df)
    totals_html = f"<p>Total denials with procedures: {total_procedures}</p><p>Total unique procedures: {total_unique_procedures}</p>"

    return render(
        request,
        "bokeh.html",
        {
            "script": script,
            "div": div,
            "df_html": df_html,
            "totals_html": totals_html + note_html,
            **context,
        },
    )


def _render_pro_category_chart(request, *, field, title, axis_label, color, top_n=15):
    """Render a bar chart of InterestedProfessional counts grouped by `field`.

    Normalizes the value (lowercase + collapsed whitespace) and aggregates the
    long tail beyond `top_n` into an "Other" bucket.
    """
    base_qs = _interested_professionals_excluding_test_emails().order_by(
        "email", "signup_date"
    )
    try:
        raw_pairs = list(base_qs.distinct("email").values_list("email", field))
    except NotSupportedError:
        # Fall back for SQLite (e.g. in tests): dedupe by email in Python,
        # keeping the earliest row per email per the order_by above.
        seen: set[str] = set()
        raw_pairs = []
        for email, value in base_qs.values_list("email", field):
            if email in seen:
                continue
            seen.add(email)
            raw_pairs.append((email, value))

    counts: dict[str, int] = {}
    for _, value in raw_pairs:
        if not value:
            normalized = "(not specified)"
        else:
            normalized = " ".join(value.lower().split())
        counts[normalized] = counts.get(normalized, 0) + 1

    df = pd.DataFrame(
        {field: list(counts.keys()), "count": list(counts.values())}
    ).sort_values("count", ascending=False)

    if df.empty:
        return HttpResponse("No pro signup data available.", content_type="text/plain")

    if len(df) > top_n:
        top_df = df.iloc[:top_n].copy()
        other_count = df.iloc[top_n:]["count"].sum()
        chart_df = pd.concat(
            [top_df, pd.DataFrame({field: ["Other"], "count": [other_count]})]
        )
    else:
        chart_df = df

    p = figure(
        title=title,
        x_range=chart_df[field].tolist(),
        height=500,
        width=900,
        toolbar_location="right",
        tools="hover,pan,box_zoom,reset,save",
        tooltips=[(axis_label, f"@{field}"), ("Count", "@count")],
    )
    source = ColumnDataSource(chart_df)
    p.vbar(
        x=field,
        top="count",
        width=0.8,
        source=source,
        color=color,
        line_color="white",
    )
    p.xaxis.major_label_orientation = 3.14 / 4
    p.xgrid.grid_line_color = None
    p.y_range.start = 0
    p.xaxis.axis_label = axis_label
    p.yaxis.axis_label = "Number of Signups"

    script, div = components(p)
    df_html = df.to_html(classes=["table", "table-striped", "table-hover"], index=False)
    total_signups = int(df["count"].sum())
    total_unique = len(df)
    totals_html = (
        f"<p>Total unique pro signups: {total_signups}</p>"
        f"<p>Distinct {axis_label.lower()} values: {total_unique}</p>"
    )

    return render(
        request,
        "bokeh.html",
        {
            "script": script,
            "div": div,
            "df_html": df_html,
            "totals_html": totals_html,
            "title": title,
        },
    )


@staff_member_required
def pro_signups_cumulative(request):
    """Cumulative growth of unique InterestedProfessional signups over time."""
    df = _unique_signups_per_day_df()

    if df.empty or "signup_date" not in df.columns:
        return HttpResponse("No signup data available.", content_type="text/plain")

    df["signup_date"] = pd.to_datetime(df["signup_date"])
    df_pivot = (
        df.pivot_table(
            index="signup_date",
            columns="clicked_for_paid",
            values="count",
            aggfunc="sum",
        )
        .fillna(0)
        .rename(columns={True: "Paid", False: "Unpaid"})
    )
    for col in ["Paid", "Unpaid"]:
        if col not in df_pivot.columns:
            df_pivot[col] = 0

    df_pivot = df_pivot.sort_index()
    df_pivot["Total"] = df_pivot["Paid"] + df_pivot["Unpaid"]
    df_pivot["Cumulative Paid"] = df_pivot["Paid"].cumsum()
    df_pivot["Cumulative Unpaid"] = df_pivot["Unpaid"].cumsum()
    df_pivot["Cumulative Total"] = df_pivot["Total"].cumsum()

    source = ColumnDataSource(df_pivot)
    p = figure(
        title="Cumulative Pro Signups",
        x_axis_type="datetime",
        height=500,
        width=900,
        tools="hover,pan,box_zoom,reset,save",
        tooltips=[
            ("Date", "@signup_date{%F}"),
            ("Cumulative Total", "@{Cumulative Total}"),
            ("Cumulative Paid", "@{Cumulative Paid}"),
            ("Cumulative Unpaid", "@{Cumulative Unpaid}"),
        ],
    )
    p.hover.formatters = {"@signup_date": "datetime"}
    p.line(
        x="signup_date",
        y="Cumulative Total",
        source=source,
        color="navy",
        line_width=2,
        legend_label="Total",
    )
    p.line(
        x="signup_date",
        y="Cumulative Paid",
        source=source,
        color="green",
        line_width=2,
        legend_label="Paid",
    )
    p.line(
        x="signup_date",
        y="Cumulative Unpaid",
        source=source,
        color="red",
        line_width=2,
        legend_label="Unpaid",
    )
    p.legend.location = "top_left"
    p.xaxis.axis_label = "Date"
    p.yaxis.axis_label = "Cumulative Number of Signups"

    script, div = components(p)
    df_html = df_pivot.to_html()
    totals_html = df_pivot[["Paid", "Unpaid", "Total"]].sum().to_frame().to_html()

    return render(
        request,
        "bokeh.html",
        {
            "script": script,
            "div": div,
            "df_html": df_html,
            "totals_html": totals_html,
            "title": "Cumulative Pro Signups",
        },
    )


@staff_member_required
def pro_signups_by_provider_type(request):
    """Bar chart of pro signups grouped by job title / provider type."""
    return _render_pro_category_chart(
        request,
        field="job_title_or_provider_type",
        title="Pro Signups by Provider Type",
        axis_label="Provider Type",
        color="steelblue",
    )


@staff_member_required
def pro_signups_by_denial_type(request):
    """Bar chart of pro signups grouped by their reported most-common denial."""
    return _render_pro_category_chart(
        request,
        field="most_common_denial",
        title="Pro Signups by Most-Common Denial",
        axis_label="Most Common Denial",
        color="darkorange",
    )


@staff_member_required
def pro_signups_dashboard(request):
    """Index page linking the pro-signup chart, table, and CSV views."""
    qs = _interested_professionals_excluding_test_emails()
    total = qs.count()
    unique_emails = qs.values("email").distinct().count()
    paid_count = qs.filter(paid=True).count()
    clicked_for_paid_count = qs.filter(clicked_for_paid=True).count()

    return render(
        request,
        "pro_signups_dashboard.html",
        {
            "total": total,
            "unique_emails": unique_emails,
            "paid_count": paid_count,
            "clicked_for_paid_count": clicked_for_paid_count,
        },
    )
