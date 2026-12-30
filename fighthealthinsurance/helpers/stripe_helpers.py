"""
Stripe webhook handling helpers for Fight Health Insurance.

Provides utilities for processing Stripe payment webhooks.
"""

import datetime
from typing import Any, Optional
from urllib.parse import urlencode

from django.conf import settings
from django.urls import reverse

from loguru import logger

from fhi_users import emails as fhi_emails
from fhi_users.audit import bound_client_ip
from fhi_users.models import ProfessionalUser, UserDomain, VerificationToken
from fighthealthinsurance.models import (
    FaxesToSend,
    InterestedProfessional,
    LostStripeSession,
    StripeWebhookEvents,
)
from fighthealthinsurance.scheduled_emails import send_again_for, unsent_emails_for
from fighthealthinsurance.utils import (
    address_refused_for_good,
    describe_error_for_logging,
    mask_email_for_logging,
)


def _session_id(session: Any) -> Optional[str]:
    return getattr(session, "id", None)


def _session_metadata(session: Any) -> Any:
    """The session's metadata, from a Stripe object or a dict."""
    try:
        return session.metadata
    except (AttributeError, TypeError):
        return session["metadata"]


def _subscription_already_paid(metadata: Any) -> bool:
    """Whether an expired checkout was for a professional subscription that has
    since been paid for in another checkout, so there is nothing to finish: its
    domain is active with a subscription, or the professional has an active
    domain. A check that can't be made counts as not paid."""
    if metadata.get("payment_type") != "professional_domain_subscription":
        return False
    domain_id = metadata.get("domain_id")
    if domain_id:
        try:
            domain = UserDomain.objects.get(id=domain_id)
            if domain.active and domain.stripe_subscription_id:
                logger.info(
                    f"Domain {domain_id} is already active with subscription, ignoring expired checkout"
                )
                return True
        except UserDomain.DoesNotExist:
            logger.info(
                f"Domain {domain_id} no longer exists, might have been recreated"
            )
    professional_id = metadata.get("professional_id")
    if professional_id:
        try:
            if UserDomain.objects.filter(
                professionaldomainrelation__professional_id=professional_id,
                professionaldomainrelation__active_domain_relation=True,
                active=True,
            ).exists():
                logger.info(
                    f"Professional {professional_id} already has active domains, ignoring expired checkout"
                )
                return True
        except Exception as e:
            logger.opt(exception=True).warning(
                "Error checking for active domains for professional "
                f"{professional_id}: {e}"
            )
    return False


class StripeWebhookHelper:
    """Helper class for processing Stripe webhook events."""

    @staticmethod
    def handle_checkout_session_completed(
        request: Any, session: Any, retry_of: Optional[datetime.datetime] = None
    ) -> None:
        """
        Handle a completed Stripe checkout session.

        Processes payment confirmations for various payment types:
        - interested_professional_signup
        - professional_domain_subscription
        - fax

        Args:
            request: Django request object
            session: Stripe session object or dict
            retry_of: When this event first came, if it failed then and any
                email it had was neither sent nor kept.
        """
        try:
            metadata = _session_metadata(session)

            payment_type: Optional[str] = None
            if "payment_type" in metadata:
                payment_type = metadata.get("payment_type")
            else:
                logger.debug(f"No payment type field found in {session}")

            if payment_type == "interested_professional_signup":
                InterestedProfessional.objects.filter(
                    id=metadata.get("interested_professional_id")
                ).update(paid=True)

            elif payment_type == "professional_domain_subscription":
                logger.debug(f"Processing professional domain subscription {session}")
                # Handle both Stripe object and dict access patterns
                if isinstance(session, dict):
                    subscription_id = session.get("subscription")
                    customer_id = session.get("customer")
                else:
                    subscription_id = getattr(session, "subscription", None)
                    customer_id = getattr(session, "customer", None)
                if subscription_id:
                    UserDomain.objects.filter(id=metadata.get("domain_id")).update(
                        stripe_subscription_id=subscription_id,
                        stripe_customer_id=customer_id,
                        active=True,
                        pending=False,
                    )
                    ProfessionalUser.objects.filter(
                        id=metadata.get("professional_id")
                    ).update(active=True)
                    user = ProfessionalUser.objects.get(
                        id=metadata.get("professional_id")
                    ).user
                    if retry_of:
                        # One left by the first try would read as already sent.
                        # An older one's email did go out.
                        VerificationToken.objects.filter(
                            user=user, created_at__gte=retry_of
                        ).delete()
                    fhi_emails.send_verification_email(
                        request,
                        user,
                        first_only=True,
                        reference=_session_id(session) or "",
                    )
                else:
                    logger.opt(exception=True).error(
                        "No subscription ID in completed checkout session"
                    )

            elif payment_type == "fax":
                # The fax started sending when it was staged, before checkout
                # opened, and paying for it is optional. Stripe's success page
                # (SendFaxView) re-dispatches, which is a no-op once the fax
                # has gone out. So a payment is only noted here: sending again
                # from this webhook would start a second, delayed send.
                # StageFaxView sends fax_request_uuid; "uuid" is read too in
                # case an older checkout carries it.
                fax_uuid = metadata.get("fax_request_uuid") or metadata.get("uuid")
                if not fax_uuid:
                    logger.warning("No fax uuid in metadata for fax payment")
                elif FaxesToSend.objects.filter(uuid=fax_uuid).exists():
                    logger.info(f"Payment arrived for fax {fax_uuid}")
                else:
                    logger.warning(f"Payment arrived for unknown fax {fax_uuid}")
            else:
                logger.warning(f"Unknown payment type: {payment_type}")
        except Exception as e:
            logger.opt(exception=True).error(
                f"Error processing checkout session: {describe_error_for_logging(e)}"
            )
            raise e

    @staticmethod
    def _build_recovery_link(
        payment_type: Optional[str], metadata: Any, lost_session: LostStripeSession
    ) -> Optional[str]:
        """Build the abandoned-cart recovery link for an expired checkout.

        The link has to point at whichever app actually serves the resume
        route, otherwise the customer lands on a 404 / SPA catch-all:

        * Professional domain subscriptions are completed in the Fight
          Paperwork SPA at ``/stripe/finish-checkout``.
        * Everything else (patient appeals, fax, pay-what-you-want, ...) is
          completed by this Django backend's ``complete_payment`` view, which
          is served on the Fight Health Insurance domain. Pointing these at
          the Fight Paperwork SPA is what produced the "Invalid Demo Type"
          error: that SPA has no ``/stripe/finish`` route, so its router
          treated ``stripe`` as a demo-type path segment.

        Returns ``None`` when we can't build a link the target app could
        actually act on, so the caller skips emailing a dead resume link.

        Hosts are read from settings so non-prod environments don't email
        users production links.
        """
        if payment_type == "professional_domain_subscription":
            # Completed in the Fight Paperwork SPA. Without both ids the SPA
            # can't resume the subscription, so skip rather than email a dead
            # link.
            domain_id = metadata.get("domain_id")
            professional_id = metadata.get("professional_id")
            if not domain_id or not professional_id:
                logger.warning(
                    "Skipping professional recovery link: missing domain_id/professional_id"
                )
                return None
            params = urlencode(
                {
                    "domain_id": domain_id,
                    "professional_id": professional_id,
                }
            )
            return (
                f"https://{settings.FIGHT_PAPERWORK_DOMAIN}"
                f"/stripe/finish-checkout?{params}"
            )
        # Completed by the Django `complete_payment` view on the Fight Health
        # Insurance domain. That view rebuilds the checkout from either a
        # `recovery_info_id` or serialized `line_items` in the metadata; if
        # neither is present (e.g. pay-what-you-want donations) it can't
        # recreate the session, so skip emailing a link that would only error.
        if not metadata.get("recovery_info_id") and not metadata.get("line_items"):
            logger.warning(
                f"Skipping recovery link for payment_type={payment_type}: "
                "no recovery_info_id or line_items in metadata"
            )
            return None
        # Use the unguessable secure_token rather than the row id so the
        # recovery URL can't be brute-forced by enumerating ids.
        params = urlencode({"token": lost_session.secure_token})
        return (
            f"https://{settings.FIGHT_HEALTH_INSURANCE_DOMAIN}"
            f"{reverse('complete_payment')}?{params}"
        )

    @staticmethod
    def handle_checkout_session_expired(
        request: Any, session: Any, retry_of: Optional[datetime.datetime] = None
    ) -> None:
        """
        Handle an expired Stripe checkout session.

        Creates a LostStripeSession record and sends a follow-up email
        to help users complete their payment.

        Args:
            request: Django request object
            session: Stripe session object or dict
            retry_of: When this event first came, if it failed then and any
                email it had was neither sent nor kept.
        """
        try:
            logger.debug(f"Checkout session expired: {session}")
            metadata = _session_metadata(session)
            payment_type = metadata.get("payment_type")
            item = "Fight Health Insurance"

            if payment_type == "fax":
                item = "Fight Health Insurance Fax"
            elif payment_type == "professional_domain_subscription":
                item = "Fight Health Insurance Professional Domain Subscription"
                if _subscription_already_paid(metadata):
                    return

            # Try to extract email from various session locations
            email: Optional[str] = None
            try:
                try:
                    email = session.customer_email
                except (AttributeError, TypeError):
                    email = session["customer_email"]
            except (KeyError, TypeError):
                pass
            if email is None:
                try:
                    try:
                        email = session.customer_details.email
                    except (AttributeError, TypeError):
                        email = session["customer_details"]["email"]
                except (KeyError, TypeError, AttributeError):
                    pass
            if email is None:
                logger.debug(
                    "No email found in expired checkout session can't send e-mail"
                )
                return

            session_id = _session_id(session)

            # Check if we already have a record for this session or similar data
            # to avoid sending duplicate emails
            existing_session = None
            if session_id:
                existing_session = LostStripeSession.objects.filter(
                    session_id=session_id
                ).first()

            if not existing_session and email and payment_type:
                existing_session = LostStripeSession.objects.filter(
                    email=email, payment_type=payment_type
                ).first()

            # Left by the first try, this session's own record is no duplicate.
            resuming = (
                retry_of is not None
                and existing_session is not None
                and existing_session.session_id == session_id
            )
            if existing_session and not resuming:
                logger.debug(
                    "Skipping duplicate lost stripe session notification for "
                    f"{mask_email_for_logging(email)}"
                )
                return

            # Client IP/ASN was stamped into the session metadata at checkout
            # creation (tracking_metadata_for_request); surface it onto its own
            # columns so abandoned-checkout abuse can be queried by IP/ASN.
            lost_session = existing_session or LostStripeSession.objects.create(
                payment_type=payment_type,
                email=email,
                session_id=session_id,
                metadata=metadata,
                # ip_address can come verbatim from the client-controlled
                # X-Forwarded-For header (never validated), so it may be
                # malformed/spoofed. Store it bounded (LostStripeSession.ip_address
                # is a CharField) so a bad value can't raise and make Stripe retry
                # this webhook.
                ip_address=bound_client_ip(metadata.get("ip_address")),
                asn=metadata.get("asn") or "",
                asn_name=metadata.get("asn_name") or "",
            )
            finish_link = StripeWebhookHelper._build_recovery_link(
                payment_type, metadata, lost_session
            )
            if finish_link:
                fhi_emails.send_checkout_session_expired(
                    request,
                    email=email,
                    item=item,
                    link=finish_link,
                    payment_type=payment_type,
                    reference=session_id or "",
                )
            else:
                logger.debug(f"Could not create finish link for {payment_type}")
        except Exception as e:
            logger.opt(exception=True).error(
                "Error processing expired checkout session: "
                f"{describe_error_for_logging(e)}"
            )
            raise

    @staticmethod
    def handle_stripe_webhook(request: Any, event: Any) -> None:
        """
        Main entry point for handling Stripe webhook events.

        Implements idempotency by checking for duplicate events. An event that
        failed is not a duplicate: Stripe sends it again because we answered
        with an error, and it is picked up where it failed.

        Args:
            request: Django request object
            event: Stripe event object
        """
        # Atomically get or create the webhook event record to avoid TOCTOU race
        event_id = event.id
        webhook_event, created = StripeWebhookEvents.objects.get_or_create(
            event_stripe_id=event_id,
            defaults={"success": False},
        )

        if not created:
            # Clearing the error claims the retry, so two deliveries at once
            # can't both take it.
            failed_before = StripeWebhookEvents.objects.filter(
                pk=webhook_event.pk, success=False, error__isnull=False
            ).update(error=None)
            if not failed_before:
                logger.debug(f"Skipping duplicate stripe event {event_id}")
                return
            webhook_event.refresh_from_db()
            logger.info(f"Stripe event {event_id} failed before; trying it again")

        reference = _session_id(event.data.object) or ""
        retry_of = None if created else webhook_event.created_at
        try:
            if webhook_event.email_queued:
                if (
                    event.type == "checkout.session.expired"
                    and _subscription_already_paid(_session_metadata(event.data.object))
                ):
                    # Paid for in another checkout since the email was kept.
                    logger.info(
                        f"Dropping the kept email for stripe event {event_id}: "
                        "already paid"
                    )
                    unsent_emails_for(reference).delete()
                else:
                    send_again_for(reference)
            elif event.type == "checkout.session.completed":
                StripeWebhookHelper.handle_checkout_session_completed(
                    request, event.data.object, retry_of=retry_of
                )
            elif event.type == "checkout.session.expired":
                StripeWebhookHelper.handle_checkout_session_expired(
                    request, event.data.object, retry_of=retry_of
                )
            else:
                logger.debug(f"Unhandled stripe event type {event.type}")

            # Update the webhook event record on success
            webhook_event.success = True
            webhook_event.save()
        except Exception as e:
            # Record the error
            webhook_event.error = str(e)[:255]  # Limit to field size
            # Once set it stays set: staff can send or delete the email while we
            # try it, and the rest of the event is still done.
            webhook_event.email_queued = (
                webhook_event.email_queued or unsent_emails_for(reference).exists()
            )
            webhook_event.save()
            logger.opt(exception=True).error(
                f"Error processing stripe webhook {event_id}: "
                f"{describe_error_for_logging(e)}"
            )
            if webhook_event.email_queued and address_refused_for_good(e):
                # Stripe sending the event again can't fix the address. Staff
                # have the email.
                return
            raise
