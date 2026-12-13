import json
import logging
import re
from django.db import transaction
from django.db.models import Sum
from rest_framework.exceptions import ValidationError
from .currency import (
    DEFAULT_TARGET_CURRENCY,
    get_exchange_rate,
    get_fallback_exchange_rate,
)
from .emailing import (
    get_staff_display_name,
    get_template_for_status,
    send_applicant_email,
)

logger = logging.getLogger(__name__)

from .models import (
    AgreementTemplate,
    AgreementTemplateClause,
    Applicant,
    ApplicantAddress,
    ApplicantAgreement,
    ApplicantProfile,
    ApplicantPayment,
    ApplicantMoneyReceipt,
    ApplicantRefund,
    ApplicantRefundBankDetail,
    ApplicantRefundReceipt,
    ApplicantStatusHistory,
    ApplicationStatus,
    ApplicantDocument,
    ApplicantNote,
)
from core.choices import (
    AgreementLanguage,
    ClauseVisibilityMode,
    PaymentInstallmentType,
    PaymentMethod,
    RefundStatus,
)
from .utils import generate_application_id

from decimal import Decimal

from django.utils import timezone
from .utils import (
    generate_payment_number,
    generate_receipt_number,
)


class SafeFormatDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


REFUND_PERCENTAGE = Decimal("80.00")
REFUND_MULTIPLIER = Decimal("0.80")


def _display_user(user):
    if not user:
        return ""

    full_name = user.get_full_name()
    return full_name or getattr(user, "username", "") or str(user)


def _staff_snapshot(staff):
    if not staff:
        return {}

    return {
        "id": str(staff.id),
        "employee_id": staff.employee_id,
        "name": _display_user(staff.user),
        "designation": getattr(staff.designation, "name", ""),
        "office": getattr(staff.office, "name", ""),
        "phone": staff.phone,
    }


def build_applicant_snapshot(applicant):
    profile = getattr(applicant, "profile", None)
    date_of_birth = getattr(applicant, "date_of_birth", None)

    if hasattr(date_of_birth, "isoformat"):
        date_of_birth_value = date_of_birth.isoformat()
    else:
        date_of_birth_value = date_of_birth

    return {
        "id": str(applicant.id),
        "application_id": applicant.application_id,
        "full_name": applicant.full_name,
        "passport_number": applicant.passport_number,
        "nid_number": applicant.nid_number,
        "date_of_birth": date_of_birth_value,
        "current_country": applicant.current_country,
        "status": getattr(applicant.status, "name", ""),
        "phone": getattr(profile, "phone", ""),
        "email": getattr(profile, "email", ""),
    }


def build_visa_job_country_snapshot(applicant):
    return {
        "visa": {
            "id": str(applicant.visa_id),
            "name": getattr(applicant.visa, "name", ""),
        },
        "job": {
            "id": str(applicant.job_id),
            "title": getattr(applicant.job, "title", ""),
        },
        "country": {
            "id": str(getattr(applicant.visa, "country_id", "")),
            "name": getattr(getattr(applicant.visa, "country", None), "name", ""),
        },
    }


def build_payment_receipt_snapshot(payment):
    return {
        "id": str(payment.id),
        "payment_number": payment.payment_number,
        "receipt_number": payment.receipt_number,
        "installment_type": payment.installment_type,
        "installment_label": payment.get_installment_type_display(),
        "payment_date": (
            payment.payment_date.isoformat()
            if hasattr(payment.payment_date, "isoformat")
            else str(payment.payment_date)
        )
        if payment.payment_date
        else None,
        "payment_method": payment.payment_method,
        "payment_method_label": payment.get_payment_method_display(),
        "currency": payment.currency,
        "amount": str(payment.amount),
        "exchange_rate": str(payment.exchange_rate),
        "euro_amount": str(payment.euro_amount),
        "reference": payment.reference,
        "note": payment.note,
    }


def build_refund_bank_snapshot(bank_detail):
    if not bank_detail:
        return {
            "is_missing": True,
        }

    return {
        "is_missing": False,
        "account_holder_name": bank_detail.account_holder_name,
        "bank_name": bank_detail.bank_name,
        "branch_name": bank_detail.branch_name,
        "district_name": bank_detail.district_name,
        "account_number_or_iban": bank_detail.account_number_or_iban,
        "routing_number": bank_detail.routing_number,
        "mobile_number": bank_detail.mobile_number,
        "country": bank_detail.country,
        "notes": bank_detail.notes,
    }


def build_payment_summary_snapshot(applicant):
    payments = list(
        applicant.payments.order_by(
            "payment_number",
        )
    )

    items = [
        {
            "id": str(payment.id),
            "payment_number": payment.payment_number,
            "installment_type": payment.installment_type,
            "installment_label": payment.get_installment_type_display(),
            "payment_date": payment.payment_date.isoformat()
            if payment.payment_date
            else None,
            "currency": payment.currency,
            "amount": str(payment.amount),
            "euro_amount": str(payment.euro_amount),
            "payment_method": payment.payment_method,
            "reference": payment.reference,
        }
        for payment in payments
    ]

    total_paid = sum(
        (payment.euro_amount for payment in payments),
        Decimal("0.00"),
    )

    refundable_total = sum(
        (
            payment.euro_amount
            for payment in payments
            if payment.installment_type
            in [
                PaymentInstallmentType.SECOND,
                PaymentInstallmentType.THIRD,
            ]
        ),
        Decimal("0.00"),
    )

    return {
        "payment_plan_installments": applicant.payment_plan_installments,
        "total_paid_euro": str(total_paid),
        "refundable_payment_total_euro": str(refundable_total),
        "payments": items,
    }


def build_refund_receipt_snapshot(refund):
    return {
        "id": str(refund.id),
        "refund_status": refund.refund_status,
        "refund_percentage": str(refund.refund_percentage),
        "refundable_payment_total": str(refund.refundable_payment_total),
        "refund_amount": str(refund.refund_amount),
        "non_refundable_amount": str(refund.non_refundable_amount),
        "refund_reason": refund.refund_reason,
        "refund_date": refund.refund_date.isoformat()
        if refund.refund_date
        else None,
        "generated_from_rejection": refund.generated_from_rejection,
    }


def build_money_receipt_summary(payment):
    return (
        f"Received {payment.amount} {payment.currency} "
        f"({payment.euro_amount} EUR) from {payment.applicant.full_name} "
        f"for {payment.get_installment_type_display()}."
    )


def build_refund_receipt_summary(refund):
    return (
        f"Refund amount {refund.refund_amount} EUR for "
        f"{refund.applicant.full_name}; {refund.refund_percentage}% of "
        f"{refund.refundable_payment_total} EUR refundable payments."
    )


def _get_company_snapshot():
    from agency.models import CompanyInformation

    company = CompanyInformation.objects.filter(
        is_active=True,
    ).first()

    if not company:
        return {}

    return {
        "id": str(company.id),
        "company_name": company.company_name,
        "phone": company.phone,
        "address": company.address,
    }


def build_agreement_context(applicant):
    payment_summary = build_payment_summary_snapshot(
        applicant,
    )
    refund_breakdown = calculate_refund_breakdown(
        applicant,
    )
    company = _get_company_snapshot()
    assigned_staff = getattr(
        getattr(applicant, "slot", None),
        "staff",
        None,
    )
    latest_refund = applicant.refunds.order_by(
        "-created_at",
    ).first()

    context = {
        "full_name": applicant.full_name,
        "applicant_name": applicant.full_name,
        "application_id": applicant.application_id,
        "applicant_id": applicant.application_id,
        "passport_number": applicant.passport_number,
        "passport": applicant.passport_number,
        "visa": getattr(applicant.visa, "name", ""),
        "visa_name": getattr(applicant.visa, "name", ""),
        "job": getattr(applicant.job, "title", ""),
        "job_title": getattr(applicant.job, "title", ""),
        "country": getattr(getattr(applicant.visa, "country", None), "name", ""),
        "country_name": getattr(getattr(applicant.visa, "country", None), "name", ""),
        "staff": _staff_snapshot(assigned_staff).get("name", ""),
        "company_name": company.get("company_name", ""),
        "company_phone": company.get("phone", ""),
        "company_address": company.get("address", ""),
        "date_of_birth": str(applicant.date_of_birth or ""),
        "passport_issue_date": str(applicant.passport_issue_date or ""),
        "passport_expiry_date": str(applicant.passport_expiry_date or ""),
        "place_of_birth": applicant.place_of_birth or "",
        "nid_number": applicant.nid_number or "",
        "current_country": applicant.current_country or getattr(getattr(applicant.visa, "country", None), "name", ""),
        "date": timezone.now().strftime("%d/%m/%Y"),
        "today": timezone.now().strftime("%d/%m/%Y"),
        "refund_percentage": str(refund_breakdown["refund_percentage"]),
        "refundable_payment_total": str(
            refund_breakdown["refundable_payment_total"]
        ),
        "refund_amount": str(refund_breakdown["refund_amount"]),
        "non_refundable_amount": str(
            refund_breakdown["non_refundable_amount"]
        ),
        "first_installment": str(
            next(
                (
                    payment.euro_amount
                    for payment in applicant.payments.order_by("payment_number")
                    if payment.installment_type == PaymentInstallmentType.INITIAL
                ),
                Decimal("0.00"),
            )
        ),
        "payment_plan_installments": applicant.payment_plan_installments,
        "total_paid_euro": payment_summary["total_paid_euro"],
        "representative_name": _staff_snapshot(assigned_staff).get("name", ""),
        "refund_reason": getattr(latest_refund, "refund_reason", ""),
    }

    return {
        "flat": context,
        "applicant": build_applicant_snapshot(
            applicant,
        ),
        "visa_job_country": build_visa_job_country_snapshot(
            applicant,
        ),
        "payment_summary": payment_summary,
        "refund_breakdown": {
            key: str(value)
            for key, value in refund_breakdown.items()
        },
        "company": company,
        "staff": _staff_snapshot(
            assigned_staff,
        ),
    }


def render_agreement_text(text, context):
    if not text:
        return ""

    flat_context = context.get("flat", {}) if isinstance(context, dict) else {}
    if not flat_context and isinstance(context, dict):
        flat_context = context

    # Case-insensitive lookup map
    lookup = {
        str(k).lower().strip(): str(v if v is not None else "")
        for k, v in flat_context.items()
    }

    # Common aliases matching templateVariables.js
    if "full_name" in lookup and "applicant_name" not in lookup:
        lookup["applicant_name"] = lookup["full_name"]
    if "applicant_name" in lookup and "full_name" not in lookup:
        lookup["full_name"] = lookup["applicant_name"]
    if "application_id" in lookup and "applicant_id" not in lookup:
        lookup["applicant_id"] = lookup["application_id"]
    if "applicant_id" in lookup and "application_id" not in lookup:
        lookup["application_id"] = lookup["applicant_id"]
    if "passport_number" in lookup and "passport" not in lookup:
        lookup["passport"] = lookup["passport_number"]
    if "passport" in lookup and "passport_number" not in lookup:
        lookup["passport_number"] = lookup["passport"]
    if "visa" in lookup and "visa_name" not in lookup:
        lookup["visa_name"] = lookup["visa"]
    if "job" in lookup and "job_title" not in lookup:
        lookup["job_title"] = lookup["job"]
    if "country" in lookup and "country_name" not in lookup:
        lookup["country_name"] = lookup["country"]

    # Match {{ key }} or { key } where key is alphanumeric + underscore
    pattern = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}|\{\s*([a-zA-Z0-9_]+)\s*\}")

    def replace_match(match):
        raw_key = match.group(1) or match.group(2)
        norm_key = (raw_key or "").lower().strip()
        return lookup.get(norm_key, match.group(0))

    try:
        return pattern.sub(replace_match, str(text))
    except Exception:
        return str(text)


def is_clause_visible_for_applicant(clause, applicant):
    if not clause.is_active:
        return False

    country_id = getattr(
        applicant.visa,
        "country_id",
        None,
    )

    if clause.visibility_mode == ClauseVisibilityMode.ALL:
        return True

    country_ids = set(
        clause.countries.values_list(
            "id",
            flat=True,
        )
    )

    if clause.visibility_mode == ClauseVisibilityMode.INCLUDE:
        if not country_ids:
            return True
        return country_id in country_ids

    if clause.visibility_mode == ClauseVisibilityMode.EXCLUDE:
        return country_id not in country_ids

    return True


def _template_title_by_language(template, language):
    if language == AgreementLanguage.ARABIC:
        return template.title_ar or template.title_en or template.title

    if language == AgreementLanguage.BANGLA:
        return template.title_bn or template.title_en or template.title

    return template.title_en or template.title


def _clause_title_by_language(clause, language):
    if language == AgreementLanguage.ARABIC:
        return clause.title_ar or clause.title_en or clause.title_bn

    if language == AgreementLanguage.BANGLA:
        return clause.title_bn or clause.title_en or clause.title_ar

    return clause.title_en or clause.title_bn or clause.title_ar


def _clause_body_by_language(clause, language):
    if language == AgreementLanguage.ARABIC:
        return clause.body_ar or clause.body_en or clause.body_bn

    if language == AgreementLanguage.BANGLA:
        return clause.body_bn or clause.body_en or clause.body_ar

    return clause.body_en or clause.body_bn or clause.body_ar


def render_agreement_template_for_applicant(template, applicant):
    context = build_agreement_context(
        applicant,
    )
    clauses = [
        clause
        for clause in template.clauses.prefetch_related(
            "countries",
        ).order_by(
            "clause_number",
        )
        if is_clause_visible_for_applicant(
            clause,
            applicant,
        )
    ]

    if not clauses and template.body:
        body_text = template.body
        if body_text.strip().startswith("{"):
            try:
                parsed_meta = json.loads(body_text)
                if isinstance(parsed_meta, dict) and (parsed_meta.get("is_extra") or parsed_meta.get("__is_extra")):
                    body_text = parsed_meta.get("details") or ""
            except Exception:
                pass

        if body_text:
            clauses = [
                AgreementTemplateClause(
                    template=template,
                    clause_number=1,
                    title_en=template.title_en or template.title,
                    title_ar=template.title_ar,
                    title_bn=template.title_bn,
                    body_en=body_text,
                )
            ]

    content = {}
    text = {}

    for language in [
        AgreementLanguage.ENGLISH,
        AgreementLanguage.ARABIC,
        AgreementLanguage.BANGLA,
    ]:
        rendered_clauses = []

        for clause in clauses:
            rendered_clauses.append(
                {
                    "clause_number": clause.clause_number,
                    "clause_key": clause.clause_key,
                    "title": render_agreement_text(
                        _clause_title_by_language(
                            clause,
                            language,
                        ),
                        context,
                    ),
                    "body": render_agreement_text(
                        _clause_body_by_language(
                            clause,
                            language,
                        ),
                        context,
                    ),
                }
            )

        content[language] = {
            "title": render_agreement_text(
                _template_title_by_language(
                    template,
                    language,
                ),
                context,
            ),
            "clauses": rendered_clauses,
        }
        text[language] = "\n\n".join(
            [
                f"{item['clause_number']}. {item['title']}\n{item['body']}"
                for item in rendered_clauses
            ]
        )

    return {
        "template": {
            "id": str(template.id),
            "title": template.title,
            "code": template.code,
            "sequence": template.sequence,
            "version": template.version,
        },
        "context": context,
        "rendered_content": content,
        "rendered_text": text,
    }


@transaction.atomic
def generate_applicant_agreement(
    *,
    applicant,
    template,
    language=AgreementLanguage.ALL,
    generated_by=None,
    notes="",
    force_new=False,
):
    if not template.is_active:
        raise ValidationError(
            {
                "template": "Agreement template is inactive."
            }
        )

    if not force_new:
        existing = ApplicantAgreement.objects.filter(
            applicant=applicant,
            template=template,
            is_active=True,
            is_void=False,
        ).first()

        if existing:
            return existing

    rendered = render_agreement_template_for_applicant(
        template,
        applicant,
    )

    agreement = ApplicantAgreement.objects.create(
        applicant=applicant,
        template=template,
        language=language,
        title=rendered["rendered_content"][AgreementLanguage.ENGLISH]["title"],
        template_version=template.version,
        rendered_content=rendered["rendered_content"],
        rendered_text=rendered["rendered_text"],
        context_snapshot=rendered["context"],
        template_snapshot=rendered["template"],
        generated_by=generated_by,
        notes=notes,
    )

    return agreement


@transaction.atomic
def regenerate_applicant_agreement(
    *,
    applicant_agreement,
    generated_by=None,
    notes="",
):
    if applicant_agreement.template is None:
        raise ValidationError(
            {
                "template": "Original agreement template is no longer available."
            }
        )

    applicant_agreement.is_active = False
    applicant_agreement.is_void = True
    applicant_agreement.save(
        update_fields=[
            "is_active",
            "is_void",
            "updated_at",
        ],
    )

    return generate_applicant_agreement(
        applicant=applicant_agreement.applicant,
        template=applicant_agreement.template,
        language=applicant_agreement.language,
        generated_by=generated_by,
        notes=notes or applicant_agreement.notes,
        force_new=True,
    )


def preview_applicant_agreement(
    *,
    applicant,
    template,
):
    return render_agreement_template_for_applicant(
        template,
        applicant,
    )


def generate_default_applicant_agreements(
    *,
    applicant,
    generated_by=None,
):
    agreements = []

    for template in AgreementTemplate.objects.filter(
        is_active=True,
    ).order_by(
        "sequence",
        "-version",
    ):
        try:
            agreements.append(
                generate_applicant_agreement(
                    applicant=applicant,
                    template=template,
                    generated_by=generated_by,
                )
            )
        except Exception as e:
            logger.exception(
                "Error generating agreement template '%s' (%s) for applicant %s: %s",
                getattr(template, "title", ""),
                getattr(template, "id", ""),
                getattr(applicant, "id", ""),
                e,
            )

    return agreements


def _get_status_by_name_or_slug(name):
    from django.db.models import Q

    slug = name.lower().replace(" ", "-")
    
    # Aliases for system-critical statuses to handle user variations (e.g. typos, numbers)
    aliases = {
        "1st Payment recieved": ["first payment received", "first payment", "1st payment", "1st payment received", "1st payment recieved"],
        "Profile Created": ["profile created"],
        "Payment Confirmed": ["payment confirmed"],
    }
    
    query = Q(slug=slug) | Q(name__iexact=name)
    
    if name in aliases:
        for alias in aliases[name]:
            alias_slug = alias.lower().replace(" ", "-")
            query = query | Q(slug=alias_slug) | Q(name__iexact=alias)
            
    return ApplicationStatus.objects.filter(query, is_active=True).first()


def _is_rejected_status(status):
    name_lower = getattr(status, "name", "").lower()
    slug_lower = getattr(status, "slug", "").lower()
    return (
        "reject" in name_lower
        or "reject" in slug_lower
    )


def get_applicant_payment_summary(applicant):
    return build_payment_summary_snapshot(applicant)


def get_refundable_payment_total(applicant):
    total = applicant.payments.filter(
        installment_type__in=[
            PaymentInstallmentType.SECOND,
            PaymentInstallmentType.THIRD,
        ],
    ).aggregate(total=Sum("euro_amount"))["total"] or Decimal("0.00")

    return Decimal(str(total)).quantize(
        Decimal("0.01")
    )


def calculate_refund_breakdown(applicant):
    refundable_total = get_refundable_payment_total(
        applicant,
    )
    refund_amount = (
        refundable_total
        * REFUND_MULTIPLIER
    ).quantize(
        Decimal("0.01")
    )
    non_refundable_amount = (
        refundable_total
        - refund_amount
    ).quantize(
        Decimal("0.01")
    )

    return {
        "refund_percentage": REFUND_PERCENTAGE,
        "refundable_payment_total": refundable_total,
        "refund_amount": refund_amount,
        "non_refundable_amount": non_refundable_amount,
    }


def is_payment_confirmed(applicant):
    if applicant.payment_plan_installments == 1:
        required_installment = PaymentInstallmentType.INITIAL
    elif applicant.payment_plan_installments == 3:
        required_installment = PaymentInstallmentType.THIRD
    else:
        required_installment = PaymentInstallmentType.SECOND

    return applicant.payments.filter(
        installment_type=required_installment,
    ).exists()


def _sync_payment_status(applicant, changed_by=None, send_email=True):
    if is_payment_confirmed(applicant):
        status = _get_status_by_name_or_slug("Payment Confirmed")
        if status and applicant.status != status:
            change_applicant_status(
                applicant=applicant,
                new_status=status,
                changed_by=changed_by,
                remarks="Status updated automatically from payment progress.",
                send_email=send_email and bool(applicant.lawyer),
                sender=applicant.lawyer,
            )
            
        # Generate default agreements when payment is confirmed
        try:
            from applicant.services import generate_default_applicant_agreements
            generate_default_applicant_agreements(applicant=applicant)
        except Exception as e:
            logger.exception(
                "Failed to auto-generate default agreements on payment confirmation for applicant %s: %s",
                getattr(applicant, "id", None),
                e,
            )
            
        return

    # Check if initial payment exists before fetching first_payment_status & profile_created_status
    if applicant.payments.filter(installment_type=PaymentInstallmentType.INITIAL).exists():
        first_payment_status = _get_status_by_name_or_slug("1st Payment recieved")
        profile_created_status = _get_status_by_name_or_slug("Profile Created")
        
        # Transition to First Payment Received
        if first_payment_status and applicant.status != first_payment_status and applicant.status != profile_created_status:
            change_applicant_status(
                applicant=applicant,
                new_status=first_payment_status,
                changed_by=changed_by,
                remarks="First payment received.",
                send_email=send_email and bool(applicant.lawyer),
                sender=applicant.lawyer,
            )
            
        # Immediately transition to Profile Created
        if profile_created_status and applicant.status != profile_created_status:
            change_applicant_status(
                applicant=applicant,
                new_status=profile_created_status,
                changed_by=changed_by,
                remarks="Profile automatically activated after first payment.",
                send_email=send_email and bool(applicant.lawyer),
                sender=applicant.lawyer,
            )


@transaction.atomic
def create_applicant(
    *,
    profile_data=None,
    refund_bank_detail_data=None,
    **applicant_data,
):
    """
    Creates an applicant together with the profile and refund bank details.
    """

    application_id = applicant_data.pop("application_id", None)
    if application_id:
        application_id = str(application_id).strip()
        if not application_id:
            application_id = None
    else:
        application_id = None

    if not applicant_data.get("status"):
        default_status = (
            ApplicationStatus.objects.filter(is_default=True, is_active=True).first()
            or ApplicationStatus.objects.filter(is_active=True).first()
        )
        if default_status:
            applicant_data["status"] = default_status

    tags_data = applicant_data.pop("tags", None)

    applicant = Applicant.objects.create(
        application_id=application_id,
        **applicant_data,
    )

    if tags_data:
        applicant.tags.set(tags_data)

    ApplicantProfile.objects.create(
        applicant=applicant,
        **(profile_data or {}),
    )

    if refund_bank_detail_data is not None:
        ApplicantRefundBankDetail.objects.create(
            applicant=applicant,
            **refund_bank_detail_data,
        )

    return applicant


@transaction.atomic
def update_applicant(
    *,
    applicant,
    profile_data=None,
    refund_bank_detail_data=None,
    **applicant_data,
):
    """
    Updates applicant, profile, and refund bank details.
    """

    tags_data = applicant_data.pop("tags", None)

    for field, value in applicant_data.items():
        setattr(
            applicant,
            field,
            value,
        )

    applicant.save()

    if tags_data is not None:
        applicant.tags.set(tags_data)

    if profile_data is not None:

        profile = getattr(applicant, "profile", None)
        if profile is None:
            profile = ApplicantProfile.objects.create(applicant=applicant)

        for field, value in profile_data.items():
            setattr(
                profile,
                field,
                value,
            )

        profile.save()

    if refund_bank_detail_data is not None:
        bank_detail = getattr(applicant, "refund_bank_detail", None)
        if bank_detail is None:
            ApplicantRefundBankDetail.objects.create(
                applicant=applicant,
                **refund_bank_detail_data,
            )
        else:
            for field, value in refund_bank_detail_data.items():
                setattr(
                    bank_detail,
                    field,
                    value,
                )
            bank_detail.save()

    return applicant


@transaction.atomic
def create_applicant_address(
    *,
    applicant,
    **address_data,
):
    """
    Creates an applicant address.
    """

    return ApplicantAddress.objects.create(
        applicant=applicant,
        **address_data,
    )


@transaction.atomic
def update_applicant_address(
    *,
    applicant_address,
    **address_data,
):
    """
    Updates an applicant address.
    """

    for field, value in address_data.items():
        setattr(
            applicant_address,
            field,
            value,
        )

    applicant_address.save()

    return applicant_address


def _calculate_euro_amount_and_rate(currency, amount, manual_exchange_rate=None):
    curr_upper = (currency or "EUR").upper()
    amt = Decimal(str(amount))

    if curr_upper == "EUR":
        return Decimal("1.00000000"), amt.quantize(Decimal("0.01"))

    if manual_exchange_rate is not None and Decimal(str(manual_exchange_rate)) > 0:
        raw_rate = Decimal(str(manual_exchange_rate))

        if curr_upper == "GBP":
            if raw_rate >= Decimal("1.0"):
                exchange_rate = raw_rate.quantize(Decimal("0.00000001"))
                euro_amount = (amt * raw_rate).quantize(Decimal("0.01"))
            else:
                euro_amount = (amt / raw_rate).quantize(Decimal("0.01"))
                exchange_rate = (Decimal("1.0") / raw_rate).quantize(Decimal("0.00000001"))
        else:
            if raw_rate > Decimal("1.0"):
                euro_amount = (amt / raw_rate).quantize(Decimal("0.01"))
                exchange_rate = (Decimal("1.0") / raw_rate).quantize(Decimal("0.00000001"))
            else:
                exchange_rate = raw_rate.quantize(Decimal("0.00000001"))
                euro_amount = (amt * raw_rate).quantize(Decimal("0.01"))

        return exchange_rate, euro_amount

    try:
        exchange_rate = get_exchange_rate(from_currency=curr_upper)
    except Exception:
        exchange_rate = get_fallback_exchange_rate(curr_upper)

    if exchange_rate > Decimal("1.0") and curr_upper != "GBP":
        euro_amount = (amt / exchange_rate).quantize(Decimal("0.01"))
        exchange_rate = (Decimal("1.0") / exchange_rate).quantize(Decimal("0.00000001"))
    else:
        euro_amount = (amt * exchange_rate).quantize(Decimal("0.01"))
        exchange_rate = exchange_rate.quantize(Decimal("0.00000001"))

    return exchange_rate, euro_amount


@transaction.atomic
def create_payment(
    *,
    applicant,
    payment_date,
    payment_method,
    currency,
    amount,
    installment_type=PaymentInstallmentType.INITIAL,
    received_by=None,
    receipt_number="",
    reference="",
    note="",
    important_note="",
    manual_exchange_rate=None,
    generated_by=None,
    countdown_days=None,
    authorized_signature_image="",
):
    """
    Creates a payment for an applicant.

    - Auto payment number
    - Calculates euro amount and stores high-precision exchange rate
    """

    payment_number = generate_payment_number(
        applicant,
    )

    curr_upper = currency.upper()
    exchange_rate, euro_amount = _calculate_euro_amount_and_rate(
        currency=curr_upper,
        amount=amount,
        manual_exchange_rate=manual_exchange_rate,
    )

    payment = ApplicantPayment.objects.create(
        applicant=applicant,
        exchange_rate=exchange_rate,
        payment_number=payment_number,
        installment_type=installment_type,
        payment_date=payment_date,
        payment_method=payment_method,
        currency=curr_upper,
        amount=amount,
        euro_amount=euro_amount,
        receipt_number=receipt_number,
        reference=reference,
        received_by=received_by,
        note=note,
        important_note=important_note,
        countdown_days=countdown_days,
        authorized_signature_image=authorized_signature_image or "",
    )

    generate_money_receipt_for_payment(
        payment,
        generated_by=generated_by,
    )

    _sync_payment_status(
        applicant,
        changed_by=received_by,
        send_email=True,
    )

    if getattr(applicant, "email", None) and getattr(applicant, "send_email_on_status_change", True):
        try:
            from applicant.emailing import enqueue_applicant_email, get_template_by_name
            tmpl = get_template_by_name("Payment Received Notification")
            if tmpl:
                context = {
                    "receipt_number": receipt_number or f"REC-{payment.id}",
                    "amount": str(amount),
                    "currency": curr_upper,
                    "installment_type": installment_type,
                    "payment_date": str(payment_date),
                    "reference": reference or "N/A",
                }
                enqueue_applicant_email(
                    applicant=applicant,
                    template=tmpl,
                    sender=applicant.lawyer,
                    **context
                )
        except Exception:
            pass

    return payment

@transaction.atomic
def update_payment(
    *,
    payment,
    **payment_data,
):
    """
    Updates an existing payment.
    Re-fetches live exchange rate and recalculates euro amount.
    """

    for field, value in payment_data.items():
        setattr(
            payment,
            field,
            value,
        )

    payment.currency = payment.currency.upper()
    curr_upper = payment.currency
    
    manual_exchange_rate = payment_data.get("manual_exchange_rate", None)
    if manual_exchange_rate is None and "exchange_rate" in payment_data:
        manual_exchange_rate = payment_data.get("exchange_rate")

    exchange_rate, euro_amount = _calculate_euro_amount_and_rate(
        currency=curr_upper,
        amount=payment.amount,
        manual_exchange_rate=manual_exchange_rate,
    )

    payment.exchange_rate = exchange_rate
    payment.euro_amount = euro_amount

    payment.save()

    _sync_payment_status(
        payment.applicant,
        changed_by=payment.received_by,
        send_email=False,
    )

    return payment


@transaction.atomic
def generate_money_receipt_for_payment(
    payment,
    generated_by=None,
    force_new=False,
):
    if not force_new:
        existing = payment.money_receipts.filter(
            is_active=True,
            is_void=False,
        ).first()

        if existing:
            return existing

    applicant = payment.applicant
    receipt_number = payment.receipt_number or generate_receipt_number(
        "MR",
    )

    if ApplicantMoneyReceipt.objects.filter(
        receipt_number=receipt_number,
    ).exists():
        receipt_number = generate_receipt_number(
            "MR",
        )

    receipt = ApplicantMoneyReceipt.objects.create(
        applicant=applicant,
        payment=payment,
        receipt_number=receipt_number,
        payment_reference=payment.reference,
        installment_type=payment.installment_type,
        installment_label=payment.get_installment_type_display(),
        payment_number=payment.payment_number,
        payment_date=payment.payment_date,
        payment_method=payment.payment_method,
        currency=payment.currency,
        amount=payment.amount,
        exchange_rate=payment.exchange_rate,
        euro_amount=payment.euro_amount,
        applicant_snapshot=build_applicant_snapshot(
            applicant,
        ),
        staff_snapshot=_staff_snapshot(
            payment.received_by,
        ),
        visa_job_country_snapshot=build_visa_job_country_snapshot(
            applicant,
        ),
        payment_snapshot=build_payment_receipt_snapshot(
            payment,
        ),
        summary_text=build_money_receipt_summary(
            payment,
        ),
        notes=payment.note,
        important_note=payment.important_note,
        generated_by=generated_by,
    )

    if not payment.receipt_number:
        payment.receipt_number = receipt.receipt_number
        payment.save(
            update_fields=[
                "receipt_number",
                "updated_at",
            ],
        )

    return receipt


@transaction.atomic
def create_or_update_applicant_refund_bank_detail(
    *,
    applicant,
    **bank_data,
):
    bank_detail, _ = ApplicantRefundBankDetail.objects.update_or_create(
        applicant=applicant,
        defaults=bank_data,
    )

    return bank_detail


@transaction.atomic
def create_refund_for_rejected_applicant(
    applicant,
    created_by=None,
    reason="",
    refund_date=None,
    refund_percentage=None,
    currency="",
    refund_amount=None,
    euro_amount=None,
    refund_method="",
    authorized_signature_image="",
    method_details=None,
):
    if not _is_rejected_status(applicant.status):
        raise ValidationError(
            {
                "status": "Applicant must be rejected before refund generation."
            }
        )

    method_details = method_details if isinstance(method_details, dict) else {}

    # Compute 2nd payment EUR base & apply custom percentage (defaults to REFUND_PERCENTAGE = 80%)
    breakdown = calculate_refund_breakdown(applicant)
    second_payments_eur = (
        applicant.payments.filter(installment_type=PaymentInstallmentType.SECOND)
        .aggregate(total=Sum("euro_amount"))
        .get("total")
    )
    base_eur = (
        Decimal(str(second_payments_eur)).quantize(Decimal("0.01"))
        if second_payments_eur is not None and Decimal(str(second_payments_eur)) > Decimal("0.00")
        else breakdown["refundable_payment_total"]
    )

    pct = (
        Decimal(str(refund_percentage)).quantize(Decimal("0.01"))
        if refund_percentage is not None
        else breakdown["refund_percentage"]
    )
    if pct < Decimal("0.00"):
        pct = Decimal("0.00")
    if pct > Decimal("100.00"):
        pct = Decimal("100.00")

    calc_eur = (base_eur * (pct / Decimal("100.00"))).quantize(Decimal("0.01"))
    if euro_amount is not None and Decimal(str(euro_amount)) > Decimal("0.00"):
        calc_eur = Decimal(str(euro_amount)).quantize(Decimal("0.01"))

    non_refundable_eur = max(Decimal("0.00"), (base_eur - calc_eur).quantize(Decimal("0.01")))

    curr_code = (currency or "EUR").strip().upper()[:3] or "EUR"
    final_amount = (
        Decimal(str(refund_amount)).quantize(Decimal("0.01"))
        if refund_amount is not None and Decimal(str(refund_amount)) > Decimal("0.00")
        else calc_eur
    )
    if curr_code == "EUR":
        final_exchange_rate = Decimal("1.00000000")
    elif calc_eur > Decimal("0.00") and final_amount > Decimal("0.00"):
        final_exchange_rate = (final_amount / calc_eur).quantize(Decimal("0.000001"))
    else:
        final_exchange_rate = Decimal("1.00000000")

    # Normalize method & extract structured method details
    method_upper = (refund_method or "").strip().upper()
    method_map = {
        "BANK": PaymentMethod.BANK,
        "BANK_TRANSFER": PaymentMethod.BANK,
        "CHEQUE": PaymentMethod.CHEQUE,
        "CASH": PaymentMethod.CASH,
        "WESTERN_UNION": PaymentMethod.WESTERN_UNION,
        "MOBILE": PaymentMethod.MOBILE_BANKING,
        "MOBILE_BANKING": PaymentMethod.MOBILE_BANKING,
    }
    resolved_method = method_map.get(method_upper, "")

    bank_detail = getattr(applicant, "refund_bank_detail", None)
    bank_snapshot = build_refund_bank_snapshot(bank_detail)
    if not resolved_method:
        resolved_method = method_map.get(bank_snapshot.get("notes"), "")

    # Merge method_details into bank_detail_snapshot for complete receipt compatibility
    merged_snapshot = dict(bank_snapshot or {})
    if method_details:
        merged_snapshot["is_missing"] = False
        merged_snapshot["method_details"] = method_details
        if resolved_method == PaymentMethod.BANK:
            merged_snapshot["bank_name"] = method_details.get("bank_name") or merged_snapshot.get("bank_name", "")
            merged_snapshot["branch_name"] = method_details.get("branch_name") or merged_snapshot.get("branch_name", "")
            merged_snapshot["account_holder_name"] = method_details.get("account_name") or merged_snapshot.get("account_holder_name", "")
            merged_snapshot["account_number_or_iban"] = method_details.get("account_number") or merged_snapshot.get("account_number_or_iban", "")
            merged_snapshot["swift_code"] = method_details.get("swift_code", "")
            merged_snapshot["transfer_date"] = method_details.get("transfer_date", "")
        elif resolved_method == PaymentMethod.CHEQUE:
            merged_snapshot["bank_name"] = method_details.get("bank_name", "")
            merged_snapshot["account_holder_name"] = method_details.get("cheque_payee_name", "")
            merged_snapshot["branch_name"] = method_details.get("cheque_branch_name", "")
        elif resolved_method == PaymentMethod.CASH:
            merged_snapshot["account_holder_name"] = method_details.get("payee_name", "")
        elif resolved_method == PaymentMethod.WESTERN_UNION:
            merged_snapshot["bank_name"] = method_details.get("transfer_service") or "Western Union"
            merged_snapshot["account_holder_name"] = method_details.get("receiver_name", "")

    cheque_number = method_details.get("cheque_number", "") if resolved_method == PaymentMethod.CHEQUE else ""
    cheque_bank_name = method_details.get("bank_name", "") if resolved_method == PaymentMethod.CHEQUE else ""
    cheque_branch_name = method_details.get("cheque_branch_name", "") if resolved_method == PaymentMethod.CHEQUE else ""
    cheque_date_raw = method_details.get("cheque_issue_date") if resolved_method == PaymentMethod.CHEQUE else None
    cheque_date = cheque_date_raw or None
    received_by_name = (
        method_details.get("payee_name")
        or method_details.get("cheque_payee_name")
        or method_details.get("receiver_name")
        or method_details.get("account_name")
        or ""
    )

    resolved_refund_date = refund_date or timezone.localdate()

    existing = ApplicantRefund.objects.filter(
        applicant=applicant,
        generated_from_rejection=True,
    ).exclude(
        refund_status=RefundStatus.CANCELLED,
    ).first()

    if existing:
        if existing.refund_status == RefundStatus.PAID:
            raise ValidationError(
                {
                    "detail": "An active paid refund already exists for this applicant. Cancel/void it first before creating a new refund."
                }
            )
        if existing.refund_status in [RefundStatus.PENDING, RefundStatus.BANK_INFO_MISSING, RefundStatus.APPROVED]:
            existing.refund_percentage = pct
            existing.refundable_payment_total = base_eur
            existing.refund_amount = final_amount
            existing.non_refundable_amount = non_refundable_eur
            existing.currency = curr_code
            existing.exchange_rate = final_exchange_rate
            existing.euro_amount = calc_eur
            existing.refund_date = resolved_refund_date
            if resolved_method:
                existing.refund_method = resolved_method
            if reason:
                existing.refund_reason = reason
            if authorized_signature_image is not None:
                existing.authorized_signature_image = authorized_signature_image or ""
            if method_details:
                existing.method_details = method_details
                existing.bank_detail_snapshot = merged_snapshot
                existing.cheque_number = cheque_number
                existing.cheque_bank_name = cheque_bank_name
                existing.cheque_branch_name = cheque_branch_name
                existing.cheque_date = cheque_date
                existing.received_by_name = received_by_name
                existing.refund_status = RefundStatus.PENDING
            existing.save()
        return existing

    if base_eur <= Decimal("0.00") and final_amount <= Decimal("0.00"):
        return None

    refund_status = (
        RefundStatus.PENDING
        if (method_details or not merged_snapshot.get("is_missing"))
        else RefundStatus.BANK_INFO_MISSING
    )

    refund = ApplicantRefund.objects.create(
        applicant=applicant,
        refund_status=refund_status,
        refund_percentage=pct,
        refundable_payment_total=base_eur,
        refund_amount=final_amount,
        non_refundable_amount=non_refundable_eur,
        currency=curr_code,
        exchange_rate=final_exchange_rate,
        euro_amount=calc_eur,
        refund_method=resolved_method,
        refund_date=resolved_refund_date,
        refund_reason=reason,
        cheque_number=cheque_number,
        cheque_bank_name=cheque_bank_name,
        cheque_branch_name=cheque_branch_name,
        cheque_date=cheque_date,
        received_by_name=received_by_name,
        authorized_signature_image=authorized_signature_image or "",
        method_details=method_details,
        generated_from_rejection=True,
        bank_detail_snapshot=merged_snapshot,
        payment_summary_snapshot=build_payment_summary_snapshot(
            applicant,
        ),
        applicant_snapshot=build_applicant_snapshot(
            applicant,
        ),
        created_by=created_by,
    )

    generate_refund_receipt_for_applicant(
        applicant,
        refund,
        generated_by=created_by,
    )

    if getattr(applicant, "email", None) and getattr(applicant, "send_email_on_status_change", True):
        try:
            from applicant.emailing import enqueue_applicant_email, get_template_by_name
            tmpl = get_template_by_name("Refund Disbursed Notification")
            if tmpl:
                context = {
                    "refund_number": f"REF-{refund.id}",
                    "amount": str(refund.refund_amount),
                    "currency": refund.currency or "EUR",
                    "refund_date": str(refund.refund_date or timezone.localdate()),
                    "refund_reason": reason or "N/A",
                }
                enqueue_applicant_email(
                    applicant=applicant,
                    template=tmpl,
                    sender=applicant.lawyer,
                    **context
                )
        except Exception:
            pass

    return refund


@transaction.atomic
def generate_refund_receipt_for_applicant(
    applicant,
    refund,
    generated_by=None,
    force_new=False,
):
    if refund.applicant_id != applicant.id:
        raise ValidationError(
            {
                "refund": "Refund does not belong to this applicant."
            }
        )

    if not force_new:
        existing = refund.receipts.filter(
            is_active=True,
            is_void=False,
        ).first()

        if existing:
            return existing

    receipt = ApplicantRefundReceipt.objects.create(
        applicant=applicant,
        refund=refund,
        receipt_number=generate_receipt_number(
            "RR",
        ),
        refund_percentage=refund.refund_percentage,
        refundable_payment_total=refund.refundable_payment_total,
        refund_amount=refund.refund_amount,
        non_refundable_amount=refund.non_refundable_amount,
        refund_reason=refund.refund_reason,
        refund_method=refund.refund_method,
        cheque_number=refund.cheque_number,
        cheque_date=refund.cheque_date,
        cheque_bank_name=refund.cheque_bank_name,
        cheque_branch_name=refund.cheque_branch_name,
        received_by_name=refund.received_by_name,
        refund_bank_snapshot=refund.bank_detail_snapshot,
        applicant_snapshot=refund.applicant_snapshot,
        payment_summary_snapshot=refund.payment_summary_snapshot,
        summary_text=build_refund_receipt_summary(
            refund,
        ),
        notes=refund.notes,
        generated_by=generated_by,
    )

    return receipt


@transaction.atomic
def mark_refund_paid(
    *,
    refund,
    approved_by=None,
    notes="",
):
    refund.refund_status = RefundStatus.PAID
    refund.approved_by = approved_by
    refund.paid_at = timezone.now()

    if notes:
        refund.notes = notes

    refund.save(
        update_fields=[
            "refund_status",
            "approved_by",
            "paid_at",
            "notes",
            "updated_at",
        ],
    )

    return refund


@transaction.atomic
def change_applicant_status(
    *,
    applicant,
    new_status,
    changed_by=None,
    remarks="",
    updated_by=None,
    sender=None,
    send_email=True,
):
    """
    Changes applicant status and
    stores status history.
    """

    old_status = applicant.status

    from django.utils import timezone

    now = timezone.now()
    applicant.status = new_status
    applicant.status_updated_at = now
    applicant.updated_at = now

    update_fields = [
        "status",
        "status_updated_at",
        "updated_at",
    ]

    if updated_by is not None:
        applicant.updated_by = updated_by
        update_fields.insert(
            1,
            "updated_by",
        )

    applicant.save(
        update_fields=update_fields,
    )

    ApplicantStatusHistory.objects.create(
        applicant=applicant,
        old_status=old_status,
        new_status=new_status,
        changed_by=changed_by,
        remarks=remarks,
    )

    if _is_rejected_status(new_status):
        create_refund_for_rejected_applicant(
            applicant,
            reason=remarks or "Application status set to rejected.",
        )

    if send_email and getattr(applicant, "send_email_on_status_change", True):
        try:
            template = get_template_for_status(new_status)

            if template is None:
                class FallbackTemplate:
                    subject = "Application Status Update: {{ current_status }}"
                    body = (
                        "<p>Dear <strong style='color: #0f172a;'>{{ applicant_name }}</strong>,</p>"
                        "<p>We are writing to inform you that there has been an update regarding your application (ID: <strong style='color: #0f172a;'>{{ applicant_id }}</strong>).</p>"
                        "<div class='status-box'>"
                        "  <span class='status-label'>New Application Status</span>"
                        "  <p class='status-value'>{{ current_status }}</p>"
                        "</div>"
                        "<p>If you have any questions or require further assistance, please do not hesitate to contact our team.</p>"
                        "<p>Best regards,<br><strong style='color: #0f172a;'>The {{ company_name }} Team</strong></p>"
                    )
                template = FallbackTemplate()

            from applicant.emailing import enqueue_applicant_email
            enqueue_applicant_email(
                applicant=applicant,
                sender=sender,
                template=template,
                staff_name=get_staff_display_name(
                    changed_by.user if changed_by else None
                ),
            )
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning(f"Status update succeeded for applicant {getattr(applicant, 'id', None)}, but email failed: {exc}")

    return applicant


@transaction.atomic
def send_manual_applicant_email(
    *,
    applicant,
    sender,
    template,
    sent_by=None,
):
    recipient_email = getattr(
        getattr(applicant, "profile", None),
        "email",
        "",
    )
    if not recipient_email:
        from rest_framework.exceptions import ValidationError
        raise ValidationError({
            "detail": f"Applicant '{applicant.full_name}' ({applicant.application_id or applicant.id}) does not have an email address configured. Please add an email address in the applicant's profile first."
        })

    return send_applicant_email(
        applicant=applicant,
        sender=sender,
        template=template,
        staff_name=get_staff_display_name(
            sent_by
        ),
        is_manual=True,
    )


@transaction.atomic
def assign_slot(
    *,
    applicant,
    slot,
):
    """
    Assign applicant to a monthly slot.

    Prevents assigning applicants
    beyond the allocated slot count.
    """

    allocated = slot.total_slot

    used = slot.applicants.exclude(
        pk=applicant.pk,
    ).count()

    if used >= allocated:
        raise ValidationError(
        {
            "slot": "This staff has no remaining slot."
        }
        )

    applicant.slot = slot

    applicant.save(
        update_fields=[
            "slot",
            "updated_at",
        ],
    )

    return applicant


@transaction.atomic
def remove_slot(
    *,
    applicant,
):
    """
    Removes slot assignment.
    """

    applicant.slot = None

    applicant.save(
        update_fields=[
            "slot",
            "updated_at",
        ],
    )

    return applicant


@transaction.atomic
def upload_document(
    *,
    applicant,
    document_type,
    file,
    title="",
    remarks="",
):
    """
    Upload a document for an applicant.
    """

    document = ApplicantDocument.objects.create(
        applicant=applicant,
        document_type=document_type,
        title=title,
        file=file,
        remarks=remarks,
    )

    return document


@transaction.atomic
def update_document(
    *,
    document,
    **document_data,
):
    """
    Update applicant document.
    """

    for field, value in document_data.items():
        setattr(
            document,
            field,
            value,
        )

    document.save()

    return document


@transaction.atomic
def verify_document(
    *,
    document,
    verified_by,
):
    """
    Marks a document as verified.
    """

    document.verified = True

    document.verified_by = verified_by

    document.verified_at = timezone.now()

    document.save(
        update_fields=[
            "verified",
            "verified_by",
            "verified_at",
            "updated_at",
        ],
    )

    return document


@transaction.atomic
def unverify_document(
    *,
    document,
):
    """
    Removes verification from a document.
    """

    document.verified = False

    document.verified_by = None

    document.verified_at = None

    document.save(
        update_fields=[
            "verified",
            "verified_by",
            "verified_at",
            "updated_at",
        ],
    )

    return document


@transaction.atomic
def add_note(
    *,
    applicant,
    staff,
    note,
    is_private=True,
):
    """
    Add an internal note.
    """

    return ApplicantNote.objects.create(
        applicant=applicant,
        staff=staff,
        note=note,
        is_private=is_private,
    )


@transaction.atomic
def update_note(
    *,
    applicant_note,
    note,
    is_private,
):
    """
    Update an applicant note.
    """

    applicant_note.note = note

    applicant_note.is_private = is_private

    applicant_note.save(
        update_fields=[
            "note",
            "is_private",
            "updated_at",
        ],
    )

    return applicant_note


@transaction.atomic
def delete_note(
    *,
    applicant_note,
):
    """
    Deletes a note.
    """

    applicant_note.delete()


@transaction.atomic
def reset_applicant(
    *,
    applicant,
    reset_by=None,
    remarks="Applicant reset after rejection.",
):
    """
    Resets a rejected applicant by deleting all associated payments,
    money receipts, refunds, refund receipts, refund bank details, and agreements.
    Resets applicant status to the initial default status and clears agreement.
    """
    from .selectors import get_default_application_status, get_application_statuses

    # Lock applicant row to prevent concurrent race conditions during reset
    applicant = Applicant.objects.select_for_update().get(pk=applicant.pk)

    # 1. Delete money receipts and payments
    ApplicantMoneyReceipt.objects.filter(applicant=applicant).delete()
    ApplicantPayment.objects.filter(applicant=applicant).delete()

    # 2. Delete refund receipts, refunds, and refund bank details
    ApplicantRefundReceipt.objects.filter(applicant=applicant).delete()
    ApplicantRefund.objects.filter(applicant=applicant).delete()
    ApplicantRefundBankDetail.objects.filter(applicant=applicant).delete()

    # 3. Delete agreements
    ApplicantAgreement.objects.filter(applicant=applicant).delete()

    # 4. Find initial status
    initial_status = get_default_application_status()
    if not initial_status:
        initial_status = get_application_statuses().first()

    from django.utils import timezone

    now = timezone.now()
    old_status = applicant.status
    applicant.status = initial_status
    applicant.agreement = None
    applicant.status_updated_at = now
    applicant.updated_at = now
    applicant.save(update_fields=["status", "agreement", "status_updated_at", "updated_at"])

    # 5. Record status history
    changed_by_profile = getattr(reset_by, "staff_profile", None) if reset_by and hasattr(reset_by, "staff_profile") else None

    ApplicantStatusHistory.objects.create(
        applicant=applicant,
        old_status=old_status,
        new_status=initial_status,
        changed_by=changed_by_profile,
        remarks=remarks or "Applicant reset after rejection.",
    )

    return applicant

