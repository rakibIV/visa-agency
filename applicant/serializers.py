import re
from rest_framework import serializers

from agency.models import (
    Lawyer,
    EmailTemplate as AgencyEmailTemplate,
)
from staff.models import StaffMonthlySlot
from visa.models import VisaJob
from country.serializers import CountrySerializer

from .models import (
    AgreementTemplate,
    AgreementTemplateClause,
    ApplicantAddress,
    ApplicantProfile,
    ApplicantTag,
    ApplicationStatus,
    ApplicantDocument,
    ApplicantMoneyReceipt,
    ApplicantNote,
    ApplicantPayment,
    ApplicantRefund,
    ApplicantRefundBankDetail,
    ApplicantRefundReceipt,
    ApplicantStatusHistory,
    Applicant,
)

from .services import (
    add_note,
    create_applicant_address,
    create_applicant,
    create_payment,
    create_or_update_applicant_refund_bank_detail,
    create_refund_for_rejected_applicant,
    generate_money_receipt_for_payment,
    generate_refund_receipt_for_applicant,
    get_applicant_payment_summary,
    calculate_refund_breakdown,
    update_applicant_address,
    update_applicant,
    update_document,
    update_note,
    update_payment,
    upload_document,
)

from .emailing import (
    send_applicant_email,
    get_template_by_name,
)
# ==========================================================
# Lookup Serializers
# ==========================================================

class ApplicationStatusSerializer(serializers.ModelSerializer):

    class Meta:
        model = ApplicationStatus

        fields = (
            "id",
            "name",
            "slug",
            "description",
            "color",
            "is_default",
            "is_final",
            "display_order",
        )

        read_only_fields = (
            "id",
        )


class ApplicantTagSerializer(serializers.ModelSerializer):

    class Meta:
        model = ApplicantTag

        fields = (
            "id",
            "name",
            "color",
        )

        read_only_fields = (
            "id",
        )


class AgreementTemplateClauseSerializer(serializers.ModelSerializer):

    class Meta:
        model = AgreementTemplateClause

        fields = (
            "id",
            "template",
            "clause_key",
            "clause_number",
            "title_en",
            "title_ar",
            "title_bn",
            "body_en",
            "body_ar",
            "body_bn",
            "visibility_mode",
            "countries",
            "visibility_rules",
            "is_active",
            "created_at",
            "updated_at",
        )

        read_only_fields = (
            "id",
            "clause_key",
            "created_at",
            "updated_at",
        )


class _NestedClauseSerializer(AgreementTemplateClauseSerializer):
    """Clause serializer used when nested inside AgreementTemplateSerializer.
    The template FK is assigned programmatically, so exclude it from validation."""

    class Meta(AgreementTemplateClauseSerializer.Meta):
        fields = tuple(
            f for f in AgreementTemplateClauseSerializer.Meta.fields if f != "template"
        )


class AgreementTemplateSerializer(serializers.ModelSerializer):
    clauses = _NestedClauseSerializer(many=True, required=False)

    class Meta:
        model = AgreementTemplate

        fields = (
            "id",
            "title",
            "code",
            "sequence",
            "body",
            "version",
            "is_active",
            "clauses",
        )

        read_only_fields = (
            "id",
        )

    def create(self, validated_data):
        from django.db import transaction
        from django.utils.text import slugify

        clauses_data = validated_data.pop("clauses", [])
        with transaction.atomic():
            template = AgreementTemplate.objects.create(**validated_data)
            self._bulk_replace_clauses(template, clauses_data, clear_existing=False)
        return template

    def update(self, instance, validated_data):
        from django.db import transaction

        clauses_data = validated_data.pop("clauses", None)
        with transaction.atomic():
            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.save()

            if clauses_data is not None:
                self._bulk_replace_clauses(instance, clauses_data, clear_existing=True)

        return instance

    def _bulk_replace_clauses(self, template, clauses_data, clear_existing=True):
        from django.utils.text import slugify

        if clear_existing:
            template.clauses.all().delete()

        if not clauses_data:
            return

        clause_objs = []
        countries_per_idx = []
        for idx, raw_clause in enumerate(clauses_data):
            clause_data = dict(raw_clause)
            clause_data.pop("id", None)
            countries = clause_data.pop("countries", [])
            if not clause_data.get("clause_key"):
                clause_data["clause_key"] = slugify(
                    clause_data.get("title_en")
                    or clause_data.get("title_bn")
                    or clause_data.get("title_ar")
                    or str(clause_data.get("clause_number", idx + 1))
                )[:100]
            clause_objs.append(
                AgreementTemplateClause(template=template, **clause_data)
            )
            countries_per_idx.append(countries)

        created_clauses = AgreementTemplateClause.objects.bulk_create(clause_objs)

        # Bulk-assign M2M countries only for clauses that specify countries
        m2m_through = AgreementTemplateClause.countries.through
        m2m_rows = []
        for clause, countries in zip(created_clauses, countries_per_idx):
            for country in countries or []:
                c_id = getattr(country, "pk", country)
                if c_id is not None:
                    m2m_rows.append(
                        m2m_through(
                            agreementtemplateclause_id=clause.pk,
                            country_id=c_id,
                        )
                    )
        if m2m_rows:
            m2m_through.objects.bulk_create(m2m_rows, ignore_conflicts=True)


class MailTriggerSerializer(serializers.Serializer):

    applicant_id = serializers.PrimaryKeyRelatedField(
        queryset=Applicant.objects.filter(
            is_deleted=False,
        ),
        write_only=True,
    )

    template_id = serializers.PrimaryKeyRelatedField(
        queryset=AgencyEmailTemplate.objects.filter(
            is_active=True,
        ),
        write_only=True,
    )

    sender_id = serializers.PrimaryKeyRelatedField(
        queryset=Lawyer.objects.filter(
            is_active=True,
        ),
        write_only=True,
    )

    def validate(self, attrs):
        attrs["applicant"] = attrs.pop("applicant_id")
        attrs["template"] = attrs.pop("template_id")
        attrs["sender"] = attrs.pop("sender_id")
        return attrs


class ApplicantStatusEmailUpdateSerializer(serializers.Serializer):

    new_status = serializers.PrimaryKeyRelatedField(
        source="status",
        queryset=ApplicationStatus.objects.filter(
            is_active=True,
        ),
    )

    sender = serializers.PrimaryKeyRelatedField(
        queryset=Lawyer.objects.filter(
            is_active=True,
        ),
        required=False,
        allow_null=True,
    )

    send_email = serializers.BooleanField(
        required=False,
        default=True,
    )

    remarks = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
    )

    def to_internal_value(self, data):
        if isinstance(data, dict) and "status" in data and "new_status" not in data:
            data = data.copy()
            data["new_status"] = data["status"]
        return super().to_internal_value(data)

    def validate_new_status(self, value):
        applicant = self.context.get("applicant")
        if not applicant:
            return value
            
        if applicant.status == value:
            return value

        from core.choices import PaymentInstallmentType
        from .services import is_payment_confirmed

        status_name_lower = (value.name or "").lower()
        status_slug_lower = (value.slug or "").lower()

        # Check for 1st Payment status
        is_1st_payment = "1st payment" in status_name_lower or "1st-payment" in status_slug_lower or "first payment" in status_name_lower
        if is_1st_payment:
            if not applicant.payments.filter(installment_type=PaymentInstallmentType.INITIAL).exists():
                raise serializers.ValidationError(
                    f"Cannot directly update status to '{value.name}' without making payment. Please record the 1st payment in the applicant's Payments section first."
                )

        # Check for 2nd Payment status
        is_2nd_payment = "2nd payment" in status_name_lower or "2nd-payment" in status_slug_lower or "second payment" in status_name_lower
        if is_2nd_payment:
            if not applicant.payments.filter(installment_type=PaymentInstallmentType.SECOND).exists():
                raise serializers.ValidationError(
                    f"Cannot directly update status to '{value.name}' without making payment. Please record the 2nd installment payment in the applicant's Payments section first."
                )

        # Check for Payment Confirmed status
        is_payment_confirmed_status = "payment confirmed" in status_name_lower or "payment-confirmed" in status_slug_lower
        if is_payment_confirmed_status:
            if not is_payment_confirmed(applicant):
                raise serializers.ValidationError(
                    "Cannot directly update status to 'Payment Confirmed' without making all payments. Please record all required installment payments first."
                )

        if not applicant.payments.exists() and not (value.slug == "disable" or "disable" in status_name_lower or "reject" in status_name_lower):
            raise serializers.ValidationError(
                "Status cannot be updated because the applicant has not made any payments. Please record a payment first."
            )
            
        return value


class ApplicantManualEmailSerializer(serializers.Serializer):

    sender = serializers.PrimaryKeyRelatedField(
        queryset=Lawyer.objects.filter(
            is_active=True,
        ),
        required=False,
        allow_null=True,
    )

    template = serializers.PrimaryKeyRelatedField(
        queryset=AgencyEmailTemplate.objects.all(),
    )



# Applicant Profile
# ==========================================================

class ApplicantProfileSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(required=False, allow_blank=True, allow_null=True)
    phone = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    emergency_contact_phone = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    preferred_refund_method = serializers.CharField(required=False, allow_blank=True, allow_null=True)

    class Meta:
        model = ApplicantProfile

        fields = (
            "id",
            "father_name",
            "mother_name",
            "phone",
            "email",
            "occupation",
            "marital_status",
            "gender",
            "nationality",
            "emergency_contact_name",
            "emergency_contact_phone",
            "emergency_contact_relation",
            "preferred_refund_method",
        )

        read_only_fields = (
            "id",
        )

    def to_internal_value(self, data):
        if hasattr(data, "dict"):
            data = data.dict()
        elif isinstance(data, dict):
            data = data.copy()
        else:
            return super().to_internal_value(data)

        for key in [
            "father_name", "mother_name", "phone", "email", "occupation",
            "marital_status", "gender", "nationality",
            "emergency_contact_name", "emergency_contact_phone", "emergency_contact_relation"
        ]:
            if key in data and data[key] in ("", "null", "None", None, "undefined"):
                data[key] = ""

        if "phone" in data and data["phone"]:
            data["phone"] = re.sub(r"[\s\-\(\)]", "", str(data["phone"]))

        if "emergency_contact_phone" in data and data["emergency_contact_phone"]:
            data["emergency_contact_phone"] = re.sub(r"[\s\-\(\)]", "", str(data["emergency_contact_phone"]))

        if "preferred_refund_method" in data and data["preferred_refund_method"] in ("", "null", "None", None, "undefined"):
            data["preferred_refund_method"] = "BANK"

        return super().to_internal_value(data)


# ==========================================================
# Applicant Address
# ==========================================================

class ApplicantAddressSerializer(serializers.ModelSerializer):

    country_name = serializers.CharField(
        source="country.name",
        read_only=True,
    )

    class Meta:
        model = ApplicantAddress

        fields = (
            "id",
            "address_type",
            "village",
            "post_office",
            "police_station",
            "district",
            "country",
            "country_name",
            "extra_fields",
        )

        read_only_fields = (
            "applicant",
            "id",
        )

    def create(self, validated_data):

        applicant = validated_data.pop(
            "applicant",
        )

        return create_applicant_address(
            applicant=applicant,
            **validated_data,
        )

    def update(self, instance, validated_data):

        validated_data.pop(
            "applicant",
            None,
        )

        return update_applicant_address(
            applicant_address=instance,
            **validated_data,
        )



# ==========================================================
# Applicant Payment
# ==========================================================

class ApplicantPaymentSerializer(serializers.ModelSerializer):

    applicant_name = serializers.CharField(
        source="applicant.full_name",
        read_only=True,
    )

    application_id = serializers.CharField(
        source="applicant.application_id",
        read_only=True,
    )

    received_by_name = serializers.SerializerMethodField()

    manual_exchange_rate = serializers.DecimalField(
        max_digits=18,
        decimal_places=8,
        required=False,
        allow_null=True,
        write_only=True,
    )

    countdown_days = serializers.IntegerField(
        required=False,
        allow_null=True,
    )

    class Meta:
        model = ApplicantPayment

        fields = (
            "id",
            "applicant",
            "application_id",
            "applicant_name",
            "payment_number",
            "installment_type",
            "receipt_number",
            "payment_date",
            "payment_method",
            "currency",
            "amount",
            "exchange_rate",
            "euro_amount",
            "reference",
            "received_by",
            "received_by_name",
            "note",
            "important_note",
            "countdown_days",
            "authorized_signature_image",
            "manual_exchange_rate",
            "created_at",
            "updated_at",
        )

        read_only_fields = (
            "applicant",
            "id",
            "payment_number",
            "exchange_rate",
            "euro_amount",
            "created_at",
            "updated_at",
        )

    def get_received_by_name(self, obj):

        if obj.received_by:
            return obj.received_by.user.get_full_name()

        return None

    def create(self, validated_data):

        return create_payment(
            **validated_data,
        )

    def update(self, instance, validated_data):

        validated_data.pop(
            "applicant",
            None,
        )

        return update_payment(
            payment=instance,
            **validated_data,
        )


class ApplicantMoneyReceiptSerializer(serializers.ModelSerializer):

    applicant_name = serializers.CharField(
        source="applicant.full_name",
        read_only=True,
    )

    application_id = serializers.CharField(
        source="applicant.application_id",
        read_only=True,
    )

    generated_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ApplicantMoneyReceipt

        fields = (
            "id",
            "applicant",
            "application_id",
            "applicant_name",
            "payment",
            "receipt_number",
            "receipt_type",
            "payment_reference",
            "installment_type",
            "installment_label",
            "payment_number",
            "payment_date",
            "payment_method",
            "currency",
            "amount",
            "exchange_rate",
            "euro_amount",
            "applicant_snapshot",
            "staff_snapshot",
            "visa_job_country_snapshot",
            "payment_snapshot",
            "summary_text",
            "notes",
            "important_note",
            "generated_by",
            "generated_by_name",
            "generated_at",
            "is_void",
            "is_active",
            "created_at",
            "updated_at",
        )

        read_only_fields = [
            "applicant",
        ]

        read_only_fields = fields

    def get_generated_by_name(self, obj):
        if obj.generated_by:
            return obj.generated_by.get_full_name()

        return None


class GenerateMoneyReceiptSerializer(serializers.Serializer):

    payment = serializers.PrimaryKeyRelatedField(
        queryset=ApplicantPayment.objects.all(),
    )

    force_new = serializers.BooleanField(
        required=False,
        default=False,
    )

    def validate_payment(self, payment):
        applicant = self.context.get(
            "applicant",
        )

        if applicant and payment.applicant_id != applicant.id:
            raise serializers.ValidationError(
                "Payment does not belong to this applicant."
            )

        return payment

    def save(self, **kwargs):
        user = self.context.get(
            "user",
        )

        return generate_money_receipt_for_payment(
            self.validated_data["payment"],
            generated_by=user if getattr(user, "is_authenticated", False) else None,
            force_new=self.validated_data.get(
                "force_new",
                False,
            ),
        )


class ApplicantRefundBankDetailSerializer(serializers.ModelSerializer):

    applicant_name = serializers.CharField(
        source="applicant.full_name",
        read_only=True,
    )

    class Meta:
        model = ApplicantRefundBankDetail

        fields = (
            "id",
            "applicant",
            "applicant_name",
            "account_holder_name",
            "bank_name",
            "branch_name",
            "district_name",
            "account_number_or_iban",
            "routing_number",
            "mobile_number",
            "country",
            "notes",
            "created_at",
            "updated_at",
        )

        read_only_fields = (
            "id",
            "applicant",
            "applicant_name",
            "created_at",
            "updated_at",
        )

    def to_internal_value(self, data):
        if hasattr(data, "dict"):
            data = data.dict()
        elif isinstance(data, dict):
            data = data.copy()
        else:
            return super().to_internal_value(data)

        for key in [
            "account_holder_name", "bank_name", "branch_name", "district_name",
            "account_number_or_iban", "routing_number", "mobile_number", "country", "notes"
        ]:
            if key in data and data[key] in ("", "null", "None", None, "undefined"):
                data[key] = ""

        if "mobile_number" in data and data["mobile_number"]:
            data["mobile_number"] = re.sub(r"[\s\-\(\)]", "", str(data["mobile_number"]))

        return super().to_internal_value(data)

    def create(self, validated_data):
        return create_or_update_applicant_refund_bank_detail(
            **validated_data,
        )

    def update(self, instance, validated_data):
        validated_data.setdefault('applicant', instance.applicant)
        return create_or_update_applicant_refund_bank_detail(
            **validated_data,
        )


class ApplicantRefundSerializer(serializers.ModelSerializer):

    applicant_name = serializers.CharField(
        source="applicant.full_name",
        read_only=True,
    )

    application_id = serializers.CharField(
        source="applicant.application_id",
        read_only=True,
    )

    receipt_count = serializers.IntegerField(
        source="receipts.count",
        read_only=True,
    )

    class Meta:
        model = ApplicantRefund

        fields = (
            "id",
            "applicant",
            "application_id",
            "applicant_name",
            "refund_status",
            "refund_type",
            "refund_basis",
            "refund_percentage",
            "refundable_payment_total",
            "refund_amount",
            "non_refundable_amount",
            "currency",
            "exchange_rate",
            "euro_amount",
            "refund_reason",
            "refund_method",
            "cheque_number",
            "cheque_date",
            "cheque_bank_name",
            "cheque_branch_name",
            "received_by_name",
            "authorized_signature_image",
            "method_details",
            "refund_date",
            "generated_from_rejection",
            "bank_detail_snapshot",
            "payment_summary_snapshot",
            "applicant_snapshot",
            "notes",
            "created_by",
            "approved_by",
            "paid_at",
            "receipt_count",
            "created_at",
            "updated_at",
        )

        read_only_fields = [
            "applicant",
        ]

        read_only_fields = fields


class ApplicantRefundSummarySerializer(serializers.Serializer):

    payment_summary = serializers.SerializerMethodField()
    refund_breakdown = serializers.SerializerMethodField()
    latest_refund = serializers.SerializerMethodField()

    def get_payment_summary(self, applicant):
        return get_applicant_payment_summary(
            applicant,
        )

    def get_refund_breakdown(self, applicant):
        breakdown = calculate_refund_breakdown(
            applicant,
        )

        return {
            key: str(value)
            for key, value in breakdown.items()
        }

    def get_latest_refund(self, applicant):
        refund = applicant.refunds.order_by(
            "-created_at",
        ).first()

        if not refund:
            return None

        return ApplicantRefundSerializer(
            refund,
        ).data


class GenerateRefundSerializer(serializers.Serializer):

    reason = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
    )

    refund_date = serializers.DateField(
        required=False,
        allow_null=True,
    )

    refund_percentage = serializers.DecimalField(
        max_digits=5,
        decimal_places=2,
        required=False,
        allow_null=True,
    )

    currency = serializers.CharField(
        max_length=10,
        required=False,
        allow_blank=True,
        default="EUR",
    )

    refund_amount = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        required=False,
        allow_null=True,
    )

    euro_amount = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        required=False,
        allow_null=True,
    )

    refund_method = serializers.CharField(
        max_length=30,
        required=False,
        allow_blank=True,
        default="",
    )

    authorized_signature_image = serializers.CharField(
        max_length=500,
        required=False,
        allow_blank=True,
        default="",
    )

    method_details = serializers.JSONField(
        required=False,
        default=dict,
    )

    def save(self, **kwargs):
        applicant = self.context["applicant"]
        user = self.context.get(
            "user",
        )

        refund = create_refund_for_rejected_applicant(
            applicant,
            created_by=user if getattr(user, "is_authenticated", False) else None,
            reason=self.validated_data.get("reason", ""),
            refund_date=self.validated_data.get("refund_date"),
            refund_percentage=self.validated_data.get("refund_percentage"),
            currency=self.validated_data.get("currency", ""),
            refund_amount=self.validated_data.get("refund_amount"),
            euro_amount=self.validated_data.get("euro_amount"),
            refund_method=self.validated_data.get("refund_method", ""),
            authorized_signature_image=self.validated_data.get("authorized_signature_image", ""),
            method_details=self.validated_data.get("method_details") or {},
        )

        if refund:
            template = get_template_by_name("Refund Confirmation")
            if template:
                try:
                    receipt_number = getattr(refund.receipts.first(), "receipt_number", f"REF-{refund.id}") if hasattr(refund, "receipts") else f"REF-{refund.id}"
                    snapshot = refund.bank_detail_snapshot or {}
                    
                    send_applicant_email(
                        applicant=applicant,
                        template=template,
                        refund_amount=str(refund.refund_amount),
                        receipt_number=receipt_number,
                        refund_method=refund.refund_method,
                        refund_method_provider=snapshot.get("bank_name", ""),
                    )
                except Exception as e:
                    import logging
                    logging.getLogger(__name__).warning(f"Failed to send Refund Confirmation email: {e}")

        return refund


class ApplicantRefundReceiptSerializer(serializers.ModelSerializer):

    applicant_name = serializers.CharField(
        source="applicant.full_name",
        read_only=True,
    )

    application_id = serializers.CharField(
        source="applicant.application_id",
        read_only=True,
    )

    generated_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ApplicantRefundReceipt

        fields = (
            "id",
            "applicant",
            "application_id",
            "applicant_name",
            "refund",
            "receipt_number",
            "receipt_type",
            "refund_percentage",
            "refundable_payment_total",
            "refund_amount",
            "non_refundable_amount",
            "refund_reason",
            "refund_method",
            "cheque_number",
            "cheque_date",
            "cheque_bank_name",
            "cheque_branch_name",
            "received_by_name",
            "refund_bank_snapshot",
            "applicant_snapshot",
            "payment_summary_snapshot",
            "summary_text",
            "notes",
            "generated_by",
            "generated_by_name",
            "generated_at",
            "is_void",
            "is_active",
            "created_at",
            "updated_at",
        )

        read_only_fields = [
            "applicant",
        ]

        read_only_fields = fields

    def get_generated_by_name(self, obj):
        if obj.generated_by:
            return obj.generated_by.get_full_name()

        return None


class GenerateRefundReceiptSerializer(serializers.Serializer):

    refund = serializers.PrimaryKeyRelatedField(
        queryset=ApplicantRefund.objects.all(),
    )

    force_new = serializers.BooleanField(
        required=False,
        default=False,
    )

    def validate_refund(self, refund):
        applicant = self.context.get(
            "applicant",
        )

        if applicant and refund.applicant_id != applicant.id:
            raise serializers.ValidationError(
                "Refund does not belong to this applicant."
            )

        return refund

    def save(self, **kwargs):
        applicant = self.context["applicant"]
        user = self.context.get(
            "user",
        )

        return generate_refund_receipt_for_applicant(
            applicant,
            self.validated_data["refund"],
            generated_by=user if getattr(user, "is_authenticated", False) else None,
            force_new=self.validated_data.get(
                "force_new",
                False,
            ),
        )


# ==========================================================
# Applicant Document
# ==========================================================

class ApplicantDocumentSerializer(serializers.ModelSerializer):
    file = serializers.FileField(required=False, allow_null=True)

    applicant_name = serializers.CharField(
        source="applicant.full_name",
        read_only=True,
    )

    verified_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ApplicantDocument

        fields = (
            "id",
            "applicant",
            "applicant_name",
            "document_type",
            "file",
            "verified",
            "verified_by",
            "verified_by_name",
            "verified_at",
            "created_at",
            "updated_at",
        )

        read_only_fields = (
            "applicant",
            "id",
            "verified",
            "verified_by",
            "verified_by_name",
            "verified_at",
            "created_at",
            "updated_at",
        )

    def get_verified_by_name(self, obj):

        if obj.verified_by:
            return obj.verified_by.user.get_full_name()

        return None

    def create(self, validated_data):

        return upload_document(
            **validated_data,
        )

    def update(self, instance, validated_data):

        validated_data.pop(
            "applicant",
            None,
        )

        return update_document(
            document=instance,
            **validated_data,
        )


# ==========================================================
# Applicant Note
# ==========================================================

class ApplicantNoteSerializer(serializers.ModelSerializer):

    applicant_name = serializers.CharField(
        source="applicant.full_name",
        read_only=True,
    )

    staff_name = serializers.SerializerMethodField()

    class Meta:
        model = ApplicantNote

        fields = (
            "id",
            "applicant",
            "applicant_name",
            "staff",
            "staff_name",
            "note",
            "created_at",
            "updated_at",
        )

        read_only_fields = (
            "applicant",
            "id",
            "created_at",
            "updated_at",
        )

    def get_staff_name(self, obj):

        return obj.staff.user.get_full_name()

    def create(self, validated_data):

        return add_note(
            **validated_data,
        )

    def update(self, instance, validated_data):

        validated_data.pop(
            "applicant",
            None,
        )

        return update_note(
            applicant_note=instance,
            **validated_data,
        )


# ==========================================================
# Applicant Status History
# ==========================================================

class ApplicantStatusHistorySerializer(serializers.ModelSerializer):

    applicant_name = serializers.CharField(
        source="applicant.full_name",
        read_only=True,
    )

    old_status_name = serializers.CharField(
        source="old_status.name",
        read_only=True,
    )

    new_status_name = serializers.CharField(
        source="new_status.name",
        read_only=True,
    )

    changed_by_name = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField(required=False)

    class Meta:
        model = ApplicantStatusHistory

        fields = (
            "id",
            "applicant",
            "applicant_name",
            "old_status",
            "old_status_name",
            "new_status",
            "new_status_name",
            "remarks",
            "changed_by",
            "changed_by_name",
            "created_at",
        )

        read_only_fields = (
            "applicant",
            "id",
        )

    def get_changed_by_name(self, obj):

        if obj.changed_by:
            return obj.changed_by.user.get_full_name()

        return None
# ==========================================================
# Applicant List Serializer
# ==========================================================

class ApplicantListSerializer(serializers.ModelSerializer):

    visa_name = serializers.CharField(
        source="visa.name",
        read_only=True,
    )

    job_name = serializers.CharField(
        source="job.title",
        read_only=True,
    )

    secondary_job_name = serializers.CharField(
        source="secondary_job.title",
        read_only=True,
    )

    status_name = serializers.CharField(
        source="status.name",
        read_only=True,
    )

    assigned_staff_name = serializers.SerializerMethodField()

    assigned_staff = serializers.SerializerMethodField()

    photo = serializers.ImageField(required=False, allow_null=True)
    email = serializers.SerializerMethodField()
    paid_installments = serializers.SerializerMethodField()
    has_initial_payment = serializers.SerializerMethodField()
    has_second_payment = serializers.SerializerMethodField()
    is_payment_confirmed = serializers.SerializerMethodField()

    def get_email(self, obj):
        profile = getattr(obj, "profile", None)
        return getattr(profile, "email", "") or ""

    def get_paid_installments(self, obj):
        return [p.installment_type for p in obj.payments.all()]

    def get_has_initial_payment(self, obj):
        from core.choices import PaymentInstallmentType
        return any(p.installment_type == PaymentInstallmentType.INITIAL for p in obj.payments.all())

    def get_has_second_payment(self, obj):
        from core.choices import PaymentInstallmentType
        return any(p.installment_type == PaymentInstallmentType.SECOND for p in obj.payments.all())

    def get_is_payment_confirmed(self, obj):
        from .services import is_payment_confirmed
        return is_payment_confirmed(obj)

    class Meta:
        model = Applicant

        fields = (
            "id",
            "application_id",
            "full_name",
            "email",
            "photo",
            "passport_number",
            "visa",
            "visa_name",
            "job",
            "job_name",
            "secondary_job",
            "secondary_job_name",
            "status",
            "status_name",
            "status_updated_at",
            "payment_plan_installments",
            "paid_installments",
            "has_initial_payment",
            "has_second_payment",
            "is_payment_confirmed",
            "assigned_staff",
            "assigned_staff_name",
            "lawyer",
            "created_at",
            "updated_at",
        )

        read_only_fields = (
            "id",
            "application_id",
            "full_name",
            "status_updated_at",
            "created_at",
            "updated_at",
        )

    def get_assigned_staff_name(self, obj):
        staff = getattr(
            getattr(obj, "slot", None),
            "staff",
            None,
        )

        if staff:
            return staff.user.get_full_name()

        return None

    def get_assigned_staff(self, obj):
        staff = getattr(
            getattr(obj, "slot", None),
            "staff",
            None,
        )

        if staff:
            return str(staff.id)

        return None


# ==========================================================
# Applicant Create / Update Serializer
# ==========================================================

class ApplicantSerializer(serializers.ModelSerializer):

    application_id = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    profile = ApplicantProfileSerializer(required=False, allow_null=True)
    refund_bank_detail = ApplicantRefundBankDetailSerializer(required=False, allow_null=True)
    photo = serializers.ImageField(required=False, allow_null=True)
    status = serializers.PrimaryKeyRelatedField(
        queryset=ApplicationStatus.objects.all(),
        required=False,
        allow_null=True,
    )
    secondary_job = serializers.PrimaryKeyRelatedField(
        queryset=VisaJob.objects.all(),
        required=False,
        allow_null=True,
    )
    slot = serializers.PrimaryKeyRelatedField(
        queryset=StaffMonthlySlot.objects.all(),
        required=False,
        allow_null=True,
    )
    agreement = serializers.PrimaryKeyRelatedField(
        queryset=AgreementTemplate.objects.all(),
        required=False,
        allow_null=True,
    )
    lawyer = serializers.PrimaryKeyRelatedField(
        queryset=Lawyer.objects.all(),
        required=False,
        allow_null=True,
    )
    passport_issue_date = serializers.DateField(required=False, allow_null=True)
    passport_expiry_date = serializers.DateField(required=False, allow_null=True)

    class Meta:
        model = Applicant

        exclude = (
            "deleted_at",
            "is_deleted",
            "created_at",
            "updated_at",
        )

        read_only_fields = (
            "created_by",
            "updated_by",
            "status_updated_at",
        )

    def to_internal_value(self, data):
        import json
        if hasattr(data, "dict"):
            data = data.dict()
        elif isinstance(data, dict):
            data = data.copy()
        else:
            return super().to_internal_value(data)

        if "profile" in data:
            if data["profile"] in ("", "null", "None", None, "undefined", {}):
                data["profile"] = None
            elif isinstance(data["profile"], str):
                try:
                    data["profile"] = json.loads(data["profile"])
                except (ValueError, TypeError):
                    data["profile"] = None

        if "refund_bank_detail" in data:
            if data["refund_bank_detail"] in ("", "null", "None", None, "undefined", {}):
                data["refund_bank_detail"] = None
            elif isinstance(data["refund_bank_detail"], str):
                try:
                    data["refund_bank_detail"] = json.loads(data["refund_bank_detail"])
                except (ValueError, TypeError):
                    data["refund_bank_detail"] = None

        if "tags" in data:
            if data["tags"] in ("", "null", "None", None, "undefined"):
                data["tags"] = []
            elif isinstance(data["tags"], str):
                try:
                    parsed_tags = json.loads(data["tags"])
                    if isinstance(parsed_tags, list):
                        data["tags"] = parsed_tags
                except (ValueError, TypeError):
                    pass

        for fk_field in ["lawyer", "slot", "secondary_job", "agreement", "status"]:
            if fk_field in data and data[fk_field] in ("", "null", "None", None, "undefined"):
                data[fk_field] = None

        for date_field in ["passport_issue_date", "passport_expiry_date"]:
            if date_field in data and data[date_field] in ("", "null", "None", None, "undefined"):
                data[date_field] = None

        if "date_of_birth" in data and isinstance(data["date_of_birth"], str):
            val = data["date_of_birth"].strip()
            if "T" in val:
                data["date_of_birth"] = val.split("T")[0]
            else:
                data["date_of_birth"] = val

        if "passport_number" in data and isinstance(data["passport_number"], str):
            data["passport_number"] = re.sub(r"\s+", "", data["passport_number"]).upper()

        if "nid_number" in data and isinstance(data["nid_number"], str):
            val = re.sub(r"[\s\-]", "", data["nid_number"])
            data["nid_number"] = val

        if "application_id" in data and data["application_id"] in ("", "null", "None", None, "undefined"):
            data["application_id"] = None

        if "photo" in data and data["photo"] in ("", "null", "None", None, "undefined"):
            data["photo"] = None

        if "payment_plan_installments" in data:
            if data["payment_plan_installments"] not in ("", None):
                try:
                    data["payment_plan_installments"] = int(data["payment_plan_installments"])
                except (ValueError, TypeError):
                    data["payment_plan_installments"] = 2
            else:
                data["payment_plan_installments"] = 2
        elif not self.instance:
            data["payment_plan_installments"] = 2

        if not self.instance and not data.get("status"):
            default_status = (
                ApplicationStatus.objects.filter(is_default=True, is_active=True).first()
                or ApplicationStatus.objects.filter(is_active=True).first()
            )
            if default_status:
                data["status"] = str(default_status.id)

        return super().to_internal_value(data)

    def validate_status(self, value):
        applicant = self.instance
        if not applicant:
            return value
            
        if getattr(applicant, "status", None) == value:
            return value
            
        if not getattr(applicant, "payments", None) or not applicant.payments.exists():
            raise serializers.ValidationError(
                "Status cannot be updated because the applicant has not made any payments."
            )
            
        if value and (value.slug == "payment-confirmed" or value.name.lower() == "payment confirmed"):
            from .services import is_payment_confirmed
            if not is_payment_confirmed(applicant):
                raise serializers.ValidationError(
                    "Cannot update status to Payment Confirmed before all installments are paid."
                )
                
        return value

    def create(self, validated_data):
        profile_data = validated_data.pop("profile", None)
        refund_bank_detail_data = validated_data.pop("refund_bank_detail", None)

        return create_applicant(
            profile_data=profile_data,
            refund_bank_detail_data=refund_bank_detail_data,
            **validated_data,
        )

    def update(
        self,
        instance,
        validated_data,
    ):
        old_status_id = instance.status_id

        profile_data = validated_data.pop("profile", None)
        refund_bank_detail_data = validated_data.pop("refund_bank_detail", None)
        new_status = validated_data.pop("status", None)

        applicant = update_applicant(
            applicant=instance,
            profile_data=profile_data,
            refund_bank_detail_data=refund_bank_detail_data,
            **validated_data,
        )

        if new_status is not None and getattr(new_status, "id", None) != old_status_id:
            from core.choices import PaymentInstallmentType
            from .services import is_payment_confirmed

            status_name_lower = (new_status.name or "").lower()
            status_slug_lower = (new_status.slug or "").lower()

            is_1st_payment = "1st payment" in status_name_lower or "1st-payment" in status_slug_lower or "first payment" in status_name_lower
            if is_1st_payment and not applicant.payments.filter(installment_type=PaymentInstallmentType.INITIAL).exists():
                raise serializers.ValidationError({
                    "status": f"Cannot directly update status to '{new_status.name}' without making payment. Please record the 1st payment first."
                })

            is_2nd_payment = "2nd payment" in status_name_lower or "2nd-payment" in status_slug_lower or "second payment" in status_name_lower
            if is_2nd_payment and not applicant.payments.filter(installment_type=PaymentInstallmentType.SECOND).exists():
                raise serializers.ValidationError({
                    "status": f"Cannot directly update status to '{new_status.name}' without making payment. Please record the 2nd installment payment first."
                })

            is_payment_confirmed_status = "payment confirmed" in status_name_lower or "payment-confirmed" in status_slug_lower
            if is_payment_confirmed_status and not is_payment_confirmed(applicant):
                raise serializers.ValidationError({
                    "status": "Cannot directly update status to 'Payment Confirmed' without making all payments. Please record all installment payments first."
                })

            if not applicant.payments.exists() and not (new_status.slug == "disable" or "disable" in status_name_lower or "reject" in status_name_lower):
                raise serializers.ValidationError({
                    "status": "Status cannot be updated because the applicant has not made any payments. Please record a payment first."
                })

            from .services import change_applicant_status
            request = self.context.get("request")
            user = getattr(request, "user", None)
            changed_by = getattr(user, "staff_profile", None) if user and getattr(user, "is_authenticated", False) else None
            
            # Use change_applicant_status to record history and send email
            change_applicant_status(
                applicant=applicant,
                new_status=new_status,
                changed_by=changed_by,
                updated_by=user,
                remarks="Status updated via Applicant Edit form.",
                sender=getattr(applicant, "lawyer", None),
                send_email=True,
            )

        return applicant


# ==========================================================
# Applicant Detail Serializer
# ==========================================================

class ApplicantDetailSerializer(serializers.ModelSerializer):

    status = ApplicationStatusSerializer(
        read_only=True,
    )

    agreement = AgreementTemplateSerializer(
        read_only=True,
    )

    profile = ApplicantProfileSerializer(
        read_only=True,
    )

    addresses = ApplicantAddressSerializer(
        many=True,
        read_only=True,
    )

    payments = ApplicantPaymentSerializer(
        many=True,
        read_only=True,
    )

    money_receipts = ApplicantMoneyReceiptSerializer(
        many=True,
        read_only=True,
    )

    refund_bank_detail = ApplicantRefundBankDetailSerializer(
        read_only=True,
    )

    refunds = ApplicantRefundSerializer(
        many=True,
        read_only=True,
    )

    refund_receipts = ApplicantRefundReceiptSerializer(
        many=True,
        read_only=True,
    )

    documents = ApplicantDocumentSerializer(
        many=True,
        read_only=True,
    )

    notes = ApplicantNoteSerializer(
        many=True,
        read_only=True,
    )

    status_history = ApplicantStatusHistorySerializer(
        many=True,
        read_only=True,
    )

    tags = ApplicantTagSerializer(
        many=True,
        read_only=True,
    )

    country = CountrySerializer(
        source="visa.country",
        read_only=True,
    )

    visa_name = serializers.CharField(
        source="visa.name",
        read_only=True,
    )

    job_name = serializers.CharField(
        source="job.title",
        read_only=True,
    )

    secondary_job_name = serializers.CharField(
        source="secondary_job.title",
        read_only=True,
    )

    slot_month = serializers.DateField(
        source="slot.allocation_month",
        read_only=True,
    )

    assigned_staff_name = serializers.SerializerMethodField()

    assigned_staff = serializers.SerializerMethodField()

    photo = serializers.ImageField(required=False, allow_null=True)

    class Meta:
        model = Applicant

        fields = (
            "id",
            "application_id",
            "full_name",
            "photo",
            "passport_number",
            "passport_issue_date",
            "passport_expiry_date",
            "nid_number",
            "date_of_birth",
            "place_of_birth",
            "current_country",
            "country",
            "payment_plan_installments",
            "visa",
            "visa_name",
            "job",
            "job_name",
            "secondary_job",
            "secondary_job_name",
            "status",
            "status_updated_at",
            "slot",
            "slot_month",
            "assigned_staff",
            "assigned_staff_name",
            "agreement",
            "lawyer",
            "tags",
            "profile",
            "addresses",
            "payments",
            "refund_bank_detail",
            "money_receipts",
            "refunds",
            "refund_receipts",
            "documents",
            "notes",
            "status_history",
            "send_email_on_status_change",
            "created_at",
            "updated_at",
        )

        read_only_fields = fields

    def get_assigned_staff_name(self, obj):
        staff = getattr(
            getattr(obj, "slot", None),
            "staff",
            None,
        )

        if staff:
            return staff.user.get_full_name()

        return None

    def get_assigned_staff(self, obj):
        staff = getattr(
            getattr(obj, "slot", None),
            "staff",
            None,
        )

        if staff:
            return str(staff.id)

        return None


class FakeLiveResultSerializer(serializers.ModelSerializer):
    status_name = serializers.CharField(source='status.name', read_only=True)
    visa_name = serializers.CharField(source='visa.name', read_only=True)
    job_name = serializers.CharField(source='job.title', read_only=True)
    country_name = serializers.CharField(source='country.name', read_only=True)
    photo = serializers.ImageField(required=False, allow_null=True)

    class Meta:
        from .models import FakeLiveResult
        model = FakeLiveResult
        fields = '__all__'
