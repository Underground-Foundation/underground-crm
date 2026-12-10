import json
import logging

import stripe
from django.conf import settings
from django.http import (
    HttpResponse,
    JsonResponse,
)
from django.shortcuts import get_object_or_404
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

logger = logging.getLogger(__name__)

_CURRENCY = "aud"


def _fit(value: str, max_len: int, field: str) -> str:
    if len(value) > max_len:
        logger.warning("Truncating field %r from %d to %d chars", field, len(value), max_len)
        return value[:max_len]
    return value


_MIN_AMOUNT_CENTS = 100  # $1.00


def _stripe_client() -> stripe.StripeClient:
    return stripe.StripeClient(settings.STRIPE_SECRET_KEY)


@require_POST
def create_payment_intent(request, page_pk: int):
    """
    Create a Stripe PaymentIntent (one-time) or Subscription (monthly/annual) for
    a donation to the given PaymentPage.

    Request body (JSON):
        amount_cents  int    Amount in AUD cents, e.g. 1000 for $10.00
        frequency     str    "once", "monthly", or "annual"
        email         str    Donor email address

    Response (JSON):
        client_secret    str   Stripe client secret for stripe.confirmPayment()
        type             str   "payment_intent" or "subscription"
        subscription_id  str   Present only when type == "subscription"
    """
    from .models import PaymentPage

    page = get_object_or_404(PaymentPage, pk=page_pk, live=True)

    try:
        data = json.loads(request.body)
        amount_cents = int(data["amount_cents"])
        frequency = data.get("frequency", "once")
        email = data.get("email", "").strip()
        first_name = _fit(data.get("first_name", "").strip(), 100, "first_name")
        middle_name = _fit(data.get("middle_name", "").strip(), 100, "middle_name")
        last_name = _fit(data.get("last_name", "").strip(), 100, "last_name")
        phone = _fit(data.get("phone", "").strip(), 30, "phone")
        address_line1 = _fit(data.get("address_line1", "").strip(), 200, "address_line1")
        address_line2 = _fit(data.get("address_line2", "").strip(), 200, "address_line2")
        address_line3 = _fit(data.get("address_line3", "").strip(), 200, "address_line3")
        city = _fit(data.get("city", "").strip(), 100, "city")
        state = _fit(data.get("state", "").strip(), 100, "state")
        postcode = _fit(data.get("postcode", "").strip(), 20, "postcode")
        country = _fit(data.get("country", "").strip(), 2, "country")
    except (json.JSONDecodeError, KeyError, ValueError, TypeError) as exc:
        logger.warning("Rejected payment request for page %s: invalid body (%r).", page_pk, exc)
        return JsonResponse({"error": "Invalid request body."}, status=400)

    logger.info("Creating %s payment of %d cents for page %s.", frequency, amount_cents, page_pk)

    if amount_cents < _MIN_AMOUNT_CENTS:
        logger.warning(
            "Rejected payment request for page %s: %d cents is too low.", page_pk, amount_cents
        )
        return JsonResponse({"error": "Minimum donation is $1.00."}, status=400)

    if frequency not in ("once", "monthly", "annual"):
        logger.warning("Rejected payment request for page %s: frequency %r.", page_pk, frequency)
        return JsonResponse({"error": "Invalid frequency."}, status=400)

    if frequency == "monthly" and not page.allow_monthly_payments:
        return JsonResponse(
            {"error": "Monthly payments are not enabled for this page."}, status=400
        )

    if frequency == "annual" and not page.allow_annual_payments:
        return JsonResponse({"error": "Annual payments are not enabled for this page."}, status=400)

    metadata = {
        "page_id": str(page.pk),
        "page_url": request.build_absolute_uri(page.url),
        "frequency": frequency,
        "donor_email": email,
        "donor_first_name": first_name,
        "donor_middle_name": middle_name,
        "donor_last_name": last_name,
        "donor_phone": phone,
        "donor_address_line1": address_line1,
        "donor_address_line2": address_line2,
        "donor_address_line3": address_line3,
        "donor_city": city,
        "donor_state": state,
        "donor_postcode": postcode,
        "donor_country": country,
    }

    client = _stripe_client()
    try:
        if frequency == "once":
            intent = client.v1.payment_intents.create(
                params={
                    "amount": amount_cents,
                    "currency": _CURRENCY,
                    "metadata": metadata,
                    "receipt_email": email or None,
                    "automatic_payment_methods": {"enabled": True},
                }
            )
            return JsonResponse({"client_secret": intent.client_secret, "type": "payment_intent"})

        interval = "month" if frequency == "monthly" else "year"
        customer = client.v1.customers.create(
            params={"email": email or None, "metadata": {"source": "payment_page"}}
        )
        price = client.v1.prices.create(
            params={
                "unit_amount": amount_cents,
                "currency": _CURRENCY,
                "recurring": {"interval": interval},
                "product_data": {"name": f"Recurring donation — {page.title}"},
            }
        )
        subscription = client.v1.subscriptions.create(
            params={
                "customer": customer.id,
                "items": [{"price": price.id}],
                "payment_behavior": "default_incomplete",
                "payment_settings": {"save_default_payment_method": "on_subscription"},
                "metadata": metadata,
                "expand": ["latest_invoice.confirmation_secret"],
            }
        )
        # Invoices no longer name their PaymentIntent; the confirmation secret is the
        # client secret of the PaymentIntent that pays the first invoice.
        client_secret = subscription.latest_invoice.confirmation_secret.client_secret
        return JsonResponse(
            {
                "client_secret": client_secret,
                "type": "subscription",
                "subscription_id": subscription.id,
            }
        )
    except stripe.StripeError as exc:
        logger.error("Stripe error creating payment for page %s: %s", page_pk, exc)
        return JsonResponse({"error": exc.user_message or "Payment setup failed."}, status=400)
    except Exception:
        # Anything else would reach the browser as an HTML 500 page, which the donation
        # form cannot parse and reports as a network error.
        logger.exception("Unexpected failure creating payment for page %s.", page_pk)
        raise


@csrf_exempt
@require_POST
def stripe_webhook(request):
    """
    Handle Stripe webhook events. Must be registered in the Stripe dashboard
    for at least: payment_intent.succeeded, invoice.paid.
    https://dashboard.stripe.com/acct_…/workbench/webhooks/create
    """
    payload = request.body
    sig_header = request.META.get("HTTP_STRIPE_SIGNATURE", "")
    webhook_secret = getattr(settings, "STRIPE_WEBHOOK_SECRET", "")

    try:
        event = stripe.Webhook.construct_event(payload, sig_header, webhook_secret)
    except (ValueError, stripe.SignatureVerificationError):
        logger.warning("Invalid Stripe webhook signature.")
        return HttpResponse(status=400)

    # Stripe objects are not dicts (since stripe-python 15), so absent fields are read
    # with getattr and metadata is converted with to_dict().
    if event.type == "payment_intent.succeeded":
        # One-off donations only: the PaymentIntent paying a subscription's invoice
        # carries no metadata, so subscription payments arrive through invoice.paid.
        pi = event.data.object
        metadata = pi.metadata.to_dict() if getattr(pi, "metadata", None) else {}
        if metadata.get("page_id"):
            from django_q.tasks import async_task

            async_task(
                "underground_payments.tasks.handle_successful_payment",
                pi.id,
                pi.amount,
                metadata,
            )

    elif event.type == "invoice.paid":
        # Every payment of a subscription, the first included. The task fetches the
        # subscription for its page metadata.
        invoice = event.data.object
        parent = getattr(invoice, "parent", None)
        subscription_details = getattr(parent, "subscription_details", None)
        subscription_id = getattr(subscription_details, "subscription", None)
        amount_paid = getattr(invoice, "amount_paid", 0)
        if subscription_id and amount_paid:
            from django_q.tasks import async_task

            async_task(
                "underground_payments.tasks.handle_successful_subscription_renewal",
                invoice.id,
                amount_paid,
                subscription_id,
            )

    return HttpResponse(status=200)
