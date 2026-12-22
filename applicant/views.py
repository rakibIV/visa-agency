
# Create your views here.
from typing import Any, cast

from django_filters.rest_framework import DjangoFilterBackend
from django.http import Http404
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.filters import (
    OrderingFilter,
    SearchFilter,
)
from rest_framework.response import Response
from rest_framework.serializers import Serializer
from rest_framework.viewsets import ModelViewSet
from django.utils import timezone
from .filters import ApplicantFilter
from .permissions import IsAdminOrReadOnly
from django.shortcuts import render
from core.choices import PaymentMethod, RefundStatus

from .filters import (
    AgreementTemplateFilter,
    ApplicantTagFilter,
    ApplicationStatusFilter,
    ApplicantPaymentFilter,
    ApplicantMoneyReceiptFilter,
    ApplicantRefundFilter,
    ApplicantRefundReceiptFilter,
    ApplicantDocumentFilter,
    ApplicantNoteFilter,
)
from django.db.models import Prefetch

from .models import (
    AgreementTemplate,
    AgreementTemplateClause,
    Applicant,
    ApplicantDocument,
    ApplicantMoneyReceipt,
    ApplicantNote,
    ApplicantPayment,
    ApplicantStatusHistory,
    ApplicantTag,
    ApplicationStatus,
)

from .selectors import (
    get_agreement_templates,
    get_applicant_tags,
    get_application_statuses,
    get_addresses,
    get_applicant_detail,
    get_applicant_by_id,
    get_applicants,
    get_documents,
    get_money_receipts,
    get_notes,
    get_payments,
    get_refund_bank_detail,
    get_refunds,
    get_refund_receipts,
    get_status_history,
)

from .serializers import (
    AgreementTemplateClauseSerializer,
    AgreementTemplateSerializer,
    ApplicantTagSerializer,
    ApplicationStatusSerializer,
    ApplicantDetailSerializer,
    ApplicantListSerializer,
    ApplicantSerializer,
    ApplicantAddressSerializer,
    ApplicantPaymentSerializer,
    ApplicantMoneyReceiptSerializer,
    ApplicantRefundBankDetailSerializer,
    ApplicantRefundSerializer,
    ApplicantRefundSummarySerializer,
    ApplicantRefundReceiptSerializer,
    GenerateMoneyReceiptSerializer,
    GenerateRefundSerializer,
    GenerateRefundReceiptSerializer,
    ApplicantDocumentSerializer,
    ApplicantNoteSerializer,
    ApplicantStatusHistorySerializer,
    ApplicantStatusEmailUpdateSerializer,
    ApplicantManualEmailSerializer,
    MailTriggerSerializer,
)
from .services import (
    change_applicant_status,
    send_manual_applicant_email,
)
from .emailing import (
    get_staff_display_name,
    send_applicant_email,
    get_template_by_name,
)


# ==========================================================
# Application Status
# ==========================================================

class ApplicationStatusViewSet(ModelViewSet):

    queryset = get_application_statuses()

    serializer_class = ApplicationStatusSerializer

    permission_classes = [
        IsAdminOrReadOnly,
    ]

    pagination_class = None

    filter_backends = [
        DjangoFilterBackend,
        SearchFilter,
        OrderingFilter,
    ]

    filterset_class = ApplicationStatusFilter

    search_fields = [
        "name",
        "slug",
        "description",
    ]

    ordering_fields = [
        "display_order",
        "name",
        "created_at",
    ]

    ordering = [
        "display_order",
        "name",
    ]

    @action(detail=False, methods=["post"], url_path="reorder")
    def reorder(self, request):
        order_ids = request.data.get("order", [])
        if not isinstance(order_ids, list):
            return Response(
                {"detail": "Expected 'order' to be a list of status IDs."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        statuses = list(ApplicationStatus.objects.filter(pk__in=order_ids))
        status_map = {str(s.pk): s for s in statuses}
        to_update = []
        for index, status_id in enumerate(order_ids, start=1):
            s_obj = status_map.get(str(status_id))
            if s_obj:
                s_obj.display_order = index
                to_update.append(s_obj)

        if to_update:
            ApplicationStatus.objects.bulk_update(to_update, ["display_order"])

        queryset = self.get_queryset()
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)



# ==========================================================
# Applicant Tag
# ==========================================================

class ApplicantTagViewSet(ModelViewSet):

    queryset = get_applicant_tags()

    serializer_class = ApplicantTagSerializer

    permission_classes = [
        IsAdminOrReadOnly,
    ]

    filter_backends = [
        DjangoFilterBackend,
        SearchFilter,
        OrderingFilter,
    ]

    filterset_class = ApplicantTagFilter

    search_fields = [
        "name",
    ]

    ordering_fields = [
        "name",
        "created_at",
    ]

    ordering = [
        "name",
    ]


# ==========================================================
# Agreement Template
# ==========================================================

class AgreementTemplateViewSet(ModelViewSet):

    queryset = get_agreement_templates()

    serializer_class = AgreementTemplateSerializer

    permission_classes = [
        IsAdminOrReadOnly,
    ]

    filter_backends = [
        DjangoFilterBackend,
        SearchFilter,
        OrderingFilter,
    ]

    filterset_class = AgreementTemplateFilter

    search_fields = [
        "title",
        "body",
    ]

    ordering_fields = [
        "title",
        "version",
        "created_at",
    ]

    ordering = [
        "title",
    ]


class AgreementTemplateClauseViewSet(ModelViewSet):

    queryset = AgreementTemplateClause.objects.select_related("template").prefetch_related("countries")

    serializer_class = AgreementTemplateClauseSerializer

    permission_classes = [
        IsAdminOrReadOnly,
    ]

    filter_backends = [
        DjangoFilterBackend,
        SearchFilter,
        OrderingFilter,
    ]

    search_fields = [
        "title_en",
        "title_ar",
        "title_bn",
        "body_en",
        "body_ar",
        "body_bn",
    ]

    ordering_fields = [
        "clause_number",
        "created_at",
    ]

    ordering = [
        "template",
        "clause_number",
    ]

    def get_queryset(self):
        queryset = super().get_queryset()
        template_id = self.kwargs.get("template_pk")

        if template_id is not None:
            queryset = queryset.filter(template_id=template_id)

        return queryset

    def perform_create(self, serializer):
        template_id = self.kwargs.get("template_pk")
        if template_id is not None:
            serializer.save(template_id=template_id)
        else:
            serializer.save()





# ==========================================================
# Applicant
# ==========================================================

class ApplicantViewSet(ModelViewSet):

    permission_classes = [
        IsAdminOrReadOnly,
    ]

    filter_backends = [
        DjangoFilterBackend,
        SearchFilter,
        OrderingFilter,
    ]

    filterset_class = ApplicantFilter

    search_fields = [
        "application_id",
        "full_name",
        "passport_number",
        "nid_number",
        "profile__phone",
        "profile__email",
        "profile__emergency_contact_phone",
    ]

    ordering_fields = [
        "application_id",
        "full_name",
        "created_at",
        "updated_at",
        "status_updated_at",
        "date_of_birth",
    ]

    ordering = [
        "-updated_at",
    ]

    def get_queryset(self):  # type: ignore[override]

        if self.action == "retrieve":
            return Applicant.objects.filter(
                pk=self.kwargs["pk"],
                is_deleted=False,
            ).select_related(
                "visa",
                "visa__country",
                "job",
                "secondary_job",
                "status",
                "slot",
                "slot__staff",
                "slot__staff__user",
                "agreement",
                "profile",
                "refund_bank_detail",
            ).prefetch_related(
                "tags",
                "addresses",
                Prefetch("payments", queryset=ApplicantPayment.objects.select_related("received_by", "received_by__user")),
                Prefetch("money_receipts", queryset=ApplicantMoneyReceipt.objects.select_related("payment", "generated_by")),
                "refunds",
                "refund_receipts",
                Prefetch("documents", queryset=ApplicantDocument.objects.select_related("verified_by", "verified_by__user")),
                Prefetch("notes", queryset=ApplicantNote.objects.select_related("staff", "staff__user")),
                Prefetch("status_history", queryset=ApplicantStatusHistory.objects.select_related(
                    "old_status", "new_status", "changed_by", "changed_by__user"
                )),
            )

        return get_applicants()

    def get_serializer_class(self):  # type: ignore[override]

        if self.action == "list":
            return ApplicantListSerializer

        if self.action == "retrieve":
            return ApplicantDetailSerializer

        return ApplicantSerializer

    def perform_create(
        self,
        serializer,
    ):

        serializer.save(
            created_by=self.request.user
            if self.request.user.is_authenticated
            else None,
            updated_by=self.request.user
            if self.request.user.is_authenticated
            else None,
        )

    def perform_update(
        self,
        serializer,
    ):

        serializer.save(
            updated_by=self.request.user
            if self.request.user.is_authenticated
            else None,
        )

    def perform_destroy(self, instance):
        instance.is_deleted = True
        instance.deleted_at = timezone.now()
        instance.save()

    @action(detail=False, methods=["get"])
    def deleted(self, request):
        from .selectors import get_deleted_applicants
        queryset = get_deleted_applicants()
        queryset = self.filter_queryset(queryset)
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = ApplicantListSerializer(page, many=True, context=self.get_serializer_context())
            return self.get_paginated_response(serializer.data)
        serializer = ApplicantListSerializer(queryset, many=True, context=self.get_serializer_context())
        return Response(serializer.data)

    @action(detail=True, methods=["post"])
    def restore(self, request, pk=None):
        from .models import Applicant
        applicant = Applicant.objects.filter(pk=pk, is_deleted=True).first()
        if not applicant:
            raise Http404("Deleted applicant not found")
        applicant.is_deleted = False
        applicant.deleted_at = None
        applicant.save()
        return Response({"status": "restored"})

    @action(
        detail=False,
        methods=[
            "post",
        ],
        url_path="trigger-send",
    )
    def trigger_send(self, request):
        serializer = MailTriggerSerializer(
            data=request.data,
        )
        serializer.is_valid(
            raise_exception=True,
        )

        validated_data = cast(
            dict[str, Any],
            getattr(serializer, "validated_data", {}) or {},
        )
        applicant = validated_data["applicant"]
        template = validated_data["template"]
        sender = validated_data["sender"]

        try:
            result = send_applicant_email(
                applicant=applicant,
                sender=sender,
                template=template,
                staff_name=get_staff_display_name(
                    request.user if request.user.is_authenticated else None
                ),
            )
        except ValidationError as exc:
            return Response(
                {
                    "detail": "Email dispatch failed.",
                    "error": exc.detail,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as exc:
            return Response(
                {
                    "detail": "Email dispatch failed.",
                    "error": str(exc),
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        return Response(
            {
                "detail": "Email sent successfully.",
                "data": result,
            },
            status=status.HTTP_200_OK,
        )

    @action(
        detail=True,
        methods=[
            "patch",
        ],
        url_path="change-status",
    )
    def change_status(self, request, pk=None):
        applicant = get_applicant_detail(pk)

        if applicant is None:
            raise Http404

        serializer = ApplicantStatusEmailUpdateSerializer(
            data=request.data,
            context={"applicant": applicant},
        )
        serializer.is_valid(
            raise_exception=True,
        )

        validated_data = cast(
            dict[str, Any],
            getattr(serializer, "validated_data", {}) or {},
        )

        changed_by = getattr(
            request.user,
            "staff_profile",
            None,
        ) if request.user.is_authenticated else None

        change_applicant_status(
            applicant=applicant,
            new_status=validated_data["status"],
            changed_by=changed_by,
            updated_by=request.user if request.user.is_authenticated else None,
            remarks=validated_data.get(
                "remarks",
                "",
            ),
            sender=validated_data.get("sender") or applicant.lawyer,
            send_email=validated_data.get("send_email", True),
        )

        return Response(
            ApplicantDetailSerializer(
                get_applicant_detail(pk),
            ).data,
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"], url_path="reset")
    def reset(self, request, pk=None):
        applicant = get_applicant_detail(pk)
        if applicant is None:
            raise Http404

        from .services import reset_applicant
        reset_applicant(
            applicant=applicant,
            reset_by=request.user if request.user.is_authenticated else None,
            remarks=request.data.get("remarks", "Applicant reset after rejection."),
        )

        return Response(
            ApplicantDetailSerializer(
                get_applicant_detail(pk),
                context=self.get_serializer_context(),
            ).data,
            status=status.HTTP_200_OK,
        )


    @action(
        detail=True,
        methods=[
            "post",
        ],
        url_path="send-email",
    )
    def send_email(self, request, pk=None):
        applicant = get_applicant_detail(pk)

        if applicant is None:
            raise Http404

        serializer = ApplicantManualEmailSerializer(
            data=request.data,
        )
        serializer.is_valid(
            raise_exception=True,
        )

        validated_data = cast(
            dict[str, Any],
            getattr(serializer, "validated_data", {}) or {},
        )

        send_manual_applicant_email(
            applicant=applicant,
            sender=validated_data.get("sender"),
            template=validated_data["template"],
            sent_by=request.user if request.user.is_authenticated else None,
        )

        return Response(
            {
                "detail": "Email sent successfully.",
            },
            status=status.HTTP_200_OK,
        )



# ==========================================================
# Applicant Address
# ==========================================================

class ApplicantNestedViewSetMixin:

    _cached_applicant = None

    def get_applicant(self):

        if getattr(self, "_cached_applicant", None) is None:
            kwargs = getattr(self, "kwargs", {})
            self._cached_applicant = get_applicant_by_id(
                kwargs.get("applicant_pk"),
            )

            if self._cached_applicant is None:
                raise Http404

        return self._cached_applicant


class ApplicantAddressViewSet(ApplicantNestedViewSetMixin, ModelViewSet):

    serializer_class = ApplicantAddressSerializer

    permission_classes = [
        IsAdminOrReadOnly,
    ]

    

    def get_queryset(self):  # type: ignore[override]

        return get_addresses(
            self.get_applicant(),
        )

    def perform_create(self, serializer):

        serializer.save(
            applicant=self.get_applicant(),
            generated_by=self.request.user
            if self.request.user.is_authenticated
            else None,
        )

    @action(
        detail=True,
        methods=[
            "post",
        ],
        url_path="generate-receipt",
    )
    def generate_receipt(self, request, applicant_pk=None, pk=None):
        payment = self.get_object()

        serializer = GenerateMoneyReceiptSerializer(
            data={
                "payment": payment.pk,
                **request.data,
            },
            context={
                "applicant": self.get_applicant(),
                "user": request.user,
            },
        )
        serializer.is_valid(
            raise_exception=True,
        )

        receipt = serializer.save()

        return Response(
            ApplicantMoneyReceiptSerializer(
                receipt,
            ).data,
            status=status.HTTP_201_CREATED,
        )


class ApplicantMoneyReceiptViewSet(ApplicantNestedViewSetMixin, ModelViewSet):

    serializer_class = ApplicantMoneyReceiptSerializer

    permission_classes = [
        IsAdminOrReadOnly,
    ]

    http_method_names = [
        "get",
        "head",
        "options",
    ]

    filter_backends = [
        DjangoFilterBackend,
        OrderingFilter,
    ]

    filterset_class = ApplicantMoneyReceiptFilter

    ordering_fields = [
        "receipt_number",
        "payment_date",
        "generated_at",
        "created_at",
    ]

    ordering = [
        "-generated_at",
    ]

    def get_queryset(self):  # type: ignore[override]

        return get_money_receipts(
            self.get_applicant(),
        )


class ApplicantRefundBankDetailViewSet(ApplicantNestedViewSetMixin, ModelViewSet):

    serializer_class = ApplicantRefundBankDetailSerializer

    permission_classes = [
        IsAdminOrReadOnly,
    ]

    http_method_names = [
        "get",
        "post",
        "put",
        "patch",
        "delete",
        "head",
        "options",
    ]

    def get_queryset(self):  # type: ignore[override]

        bank_detail = get_refund_bank_detail(
            self.get_applicant(),
        )

        if bank_detail is None:
            return self.serializer_class.Meta.model.objects.none()

        return self.serializer_class.Meta.model.objects.filter(
            pk=bank_detail.pk,
        )

    def list(self, request, *args, **kwargs):
        bank_detail = get_refund_bank_detail(
            self.get_applicant(),
        )

        if bank_detail is None:
            return Response(
                [],
                status=status.HTTP_200_OK,
            )

        return Response(
            [
                self.get_serializer(
                    bank_detail,
                ).data
            ],
            status=status.HTTP_200_OK,
        )

    def create(self, request, *args, **kwargs):
        bank_detail = get_refund_bank_detail(
            self.get_applicant(),
        )
        serializer = self.get_serializer(
            bank_detail,
            data=request.data,
            partial=bank_detail is not None,
        )
        serializer.is_valid(
            raise_exception=True,
        )
        serializer.save(
            applicant=self.get_applicant(),
        )

        return Response(
            serializer.data,
            status=status.HTTP_200_OK
            if bank_detail
            else status.HTTP_201_CREATED,
        )

    def perform_create(self, serializer):

        serializer.save(
            applicant=self.get_applicant(),
        )


class ApplicantRefundViewSet(ApplicantNestedViewSetMixin, ModelViewSet):

    serializer_class = ApplicantRefundSerializer

    permission_classes = [
        IsAdminOrReadOnly,
    ]

    http_method_names = [
        "get",
        "post",
        "delete",
        "head",
        "options",
    ]

    filter_backends = [
        DjangoFilterBackend,
        OrderingFilter,
    ]

    filterset_class = ApplicantRefundFilter

    ordering_fields = [
        "refund_date",
        "refund_amount",
        "created_at",
    ]

    ordering = [
        "-refund_date",
    ]

    def get_queryset(self):  # type: ignore[override]

        return get_refunds(
            self.get_applicant(),
        )

    def create(self, request, *args, **kwargs):
        serializer = GenerateRefundSerializer(
            data=request.data,
            context={
                "applicant": self.get_applicant(),
                "user": request.user,
            },
        )
        serializer.is_valid(
            raise_exception=True,
        )

        refund = serializer.save()

        if refund is None:
            return Response(
                {
                    "detail": "No refundable payment total is available."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            self.get_serializer(
                refund,
            ).data,
            status=status.HTTP_201_CREATED,
        )

    @action(
        detail=False,
        methods=[
            "get",
        ],
        url_path="summary",
    )
    def summary(self, request, applicant_pk=None):
        return Response(
            ApplicantRefundSummarySerializer(
                self.get_applicant(),
            ).data,
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"], url_path="mark_as_paid")
    def mark_as_paid(self, request, applicant_pk=None, pk=None):
        refund = self.get_object()
        
        if refund.refund_status == RefundStatus.PAID:
            return Response({"detail": "Refund is already marked as paid."}, status=status.HTTP_400_BAD_REQUEST)

        refund.refund_status = RefundStatus.PAID
        refund.save(update_fields=["refund_status", "updated_at"])

        template = get_template_by_name("Refund Payment Sent")
        if template:
            try:
                # Need to find the latest refund receipt for the receipt_number
                receipt_number = getattr(refund.receipts.first(), "receipt_number", f"REF-{refund.id}") if hasattr(refund, "receipts") else f"REF-{refund.id}"
                
                # Method and provider from bank_detail_snapshot
                snapshot = refund.bank_detail_snapshot or {}
                
                send_applicant_email(
                    applicant=self.get_applicant(),
                    template=template,
                    refund_amount=str(refund.refund_amount),
                    receipt_number=receipt_number,
                    refund_method=refund.refund_method,
                    refund_method_provider=snapshot.get("bank_name", ""),
                )
            except Exception as e:
                import logging
                logging.getLogger(__name__).warning(f"Failed to send Refund Payment Sent email: {e}")

        return Response(self.get_serializer(refund).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="set-status")
    def set_status(self, request, applicant_pk=None, pk=None):
        from django.utils import timezone
        from applicant.services import _is_rejected_status

        refund = self.get_object()
        target_status = (request.data.get("status") or "").strip().lower()
        reason = (request.data.get("reason") or "").strip()

        allowed_statuses = {
            RefundStatus.DRAFT,
            RefundStatus.APPROVED,
            RefundStatus.PAID,
            RefundStatus.NOT_APPLICABLE,
        }
        if target_status not in allowed_statuses:
            return Response(
                {"detail": f"Invalid status '{target_status}'. Allowed: draft, approved, paid, not_applicable."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if refund.refund_status == RefundStatus.PAID:
            return Response(
                {"detail": "Refund is already PAID (terminal state) and cannot be changed."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        applicant = self.get_applicant()

        if target_status == RefundStatus.APPROVED and not _is_rejected_status(applicant.status):
            return Response(
                {"detail": "Applicant must be Rejected in the main workflow before approving the refund for payout."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        update_fields = ["refund_status", "updated_at"]
        refund.refund_status = target_status

        if target_status == RefundStatus.APPROVED:
            if getattr(request.user, "is_authenticated", False):
                refund.approved_by = request.user
                update_fields.append("approved_by")
        elif target_status == RefundStatus.PAID:
            refund.paid_at = timezone.now()
            update_fields.append("paid_at")
        elif target_status == RefundStatus.NOT_APPLICABLE:
            if reason:
                existing_notes = (refund.notes or "").strip()
                note_line = f"[Not Applicable] {reason}"
                refund.notes = f"{existing_notes}\n{note_line}".strip() if existing_notes else note_line
                update_fields.append("notes")
            if hasattr(refund, "receipts"):
                refund.receipts.filter(is_void=False).update(is_void=True)

        refund.save(update_fields=update_fields)

        if target_status == RefundStatus.PAID:
            template = get_template_by_name("Refund Payment Sent")
            if template:
                try:
                    receipt_number = (
                        getattr(refund.receipts.first(), "receipt_number", f"REF-{refund.id}")
                        if hasattr(refund, "receipts")
                        else f"REF-{refund.id}"
                    )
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
                    logging.getLogger(__name__).warning(f"Failed to send Refund Payment Sent email: {e}")

        return Response(self.get_serializer(refund).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="cancel")
    def cancel(self, request, applicant_pk=None, pk=None):
        refund = self.get_object()

        if refund.refund_status == RefundStatus.CANCELLED:
            return Response(
                {"detail": "Refund is already cancelled."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        cancel_reason = (request.data.get("reason") or "").strip()
        refund.refund_status = RefundStatus.CANCELLED
        if cancel_reason:
            existing_notes = (refund.notes or "").strip()
            note_line = f"[Cancelled] {cancel_reason}"
            refund.notes = f"{existing_notes}\n{note_line}".strip() if existing_notes else note_line
        refund.save(update_fields=["refund_status", "notes", "updated_at"])

        # Mark linked refund receipts as void so audit trail stays intact
        if hasattr(refund, "receipts"):
            refund.receipts.filter(is_void=False).update(is_void=True)

        return Response(self.get_serializer(refund).data, status=status.HTTP_200_OK)

    def destroy(self, request, *args, **kwargs):
        refund = self.get_object()
        if refund.refund_status == RefundStatus.PAID and not getattr(request.user, "is_superuser", False):
            return Response(
                {"detail": "Paid refunds cannot be deleted. Please cancel/void the refund instead to preserve the audit trail."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return super().destroy(request, *args, **kwargs)


class ApplicantRefundReceiptViewSet(ApplicantNestedViewSetMixin, ModelViewSet):

    serializer_class = ApplicantRefundReceiptSerializer

    permission_classes = [
        IsAdminOrReadOnly,
    ]

    http_method_names = [
        "get",
        "post",
        "delete",
        "head",
        "options",
    ]

    filter_backends = [
        DjangoFilterBackend,
        OrderingFilter,
    ]

    filterset_class = ApplicantRefundReceiptFilter

    ordering_fields = [
        "receipt_number",
        "generated_at",
        "created_at",
    ]

    ordering = [
        "-generated_at",
    ]

    def get_queryset(self):  # type: ignore[override]

        return get_refund_receipts(
            self.get_applicant(),
        )

    def create(self, request, *args, **kwargs):
        serializer = GenerateRefundReceiptSerializer(
            data=request.data,
            context={
                "applicant": self.get_applicant(),
                "user": request.user,
            },
        )
        serializer.is_valid(
            raise_exception=True,
        )

        receipt = serializer.save()

        return Response(
            self.get_serializer(
                receipt,
            ).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["get"], url_path="print")
    def print_receipt(self, request, applicant_pk=None, pk=None):
        
        
        receipt = self.get_object()
        applicant = receipt.applicant
        
        from agency.models import CompanyInformation
        company = CompanyInformation.objects.first()
        
        context = {
            "receipt": receipt,
            "applicant": applicant,
            "profile": getattr(applicant, "profile", None),
            "company": company,
        }
        
        if receipt.refund_method == PaymentMethod.CHEQUE:
            template_name = "applicant/receipts/cheque_receipt.html"
        elif receipt.refund_method == PaymentMethod.BANK:
            template_name = "applicant/receipts/bank_receipt.html"
        else:
            template_name = "applicant/receipts/cash_receipt.html"
            
        return render(request, template_name, context)


# ==========================================================
# Applicant Payment
# ==========================================================

class ApplicantPaymentViewSet(ApplicantNestedViewSetMixin, ModelViewSet):

    serializer_class = ApplicantPaymentSerializer

    permission_classes = [
        IsAdminOrReadOnly,
    ]

    filter_backends = [
        DjangoFilterBackend,
        OrderingFilter,
    ]

    filterset_class = ApplicantPaymentFilter

    ordering_fields = [
        "payment_number",
        "payment_date",
        "created_at",
    ]

    ordering = [
        "-payment_date",
    ]

    def get_queryset(self):  # type: ignore[override]

        return get_payments(
            self.get_applicant(),
        )

    def perform_create(self, serializer):

        serializer.save(
            applicant=self.get_applicant(),
        )



# ==========================================================
# Applicant Document
# ==========================================================

class ApplicantDocumentViewSet(ApplicantNestedViewSetMixin, ModelViewSet):

    serializer_class = ApplicantDocumentSerializer

    permission_classes = [
        IsAdminOrReadOnly,
    ]

    filter_backends = [
        DjangoFilterBackend,
        OrderingFilter,
    ]

    filterset_class = ApplicantDocumentFilter

    ordering_fields = [
        "document_type",
        "created_at",
    ]

    ordering = [
        "document_type",
    ]

    def get_queryset(self):  # type: ignore[override]

        return get_documents(
            self.get_applicant(),
        )

    def perform_create(self, serializer):

        serializer.save(
            applicant=self.get_applicant(),
        )


# ==========================================================
# Applicant Note
# ==========================================================

class ApplicantNoteViewSet(ApplicantNestedViewSetMixin, ModelViewSet):

    serializer_class = ApplicantNoteSerializer

    permission_classes = [
        IsAdminOrReadOnly,
    ]

    filter_backends = [
        DjangoFilterBackend,
        OrderingFilter,
    ]

    filterset_class = ApplicantNoteFilter

    ordering_fields = [
        "created_at",
    ]

    ordering = [
        "-created_at",
    ]

    def get_queryset(self):  # type: ignore[override]

        return get_notes(
            self.get_applicant(),
        )

    def perform_create(self, serializer):

        serializer.save(
            applicant=self.get_applicant(),
        )


# ==========================================================
# Applicant Status History
# ==========================================================

class ApplicantStatusHistoryViewSet(ApplicantNestedViewSetMixin, ModelViewSet):

    serializer_class = ApplicantStatusHistorySerializer

    permission_classes = [
        IsAdminOrReadOnly,
    ]

    http_method_names = [
        "get",
        "patch",
        "delete",
        "head",
        "options",
    ]

    filter_backends = [
        OrderingFilter,
    ]

    ordering_fields = [
        "created_at",
    ]

    ordering = [
        "-created_at",
    ]

    def get_queryset(self):  # type: ignore[override]
        applicant = self.get_applicant()
        if not applicant:
            return ApplicantStatusHistory.objects.none()
        return get_status_history(applicant)

    def perform_update(self, serializer):
        instance = serializer.save()
        applicant = instance.applicant
        latest_history = ApplicantStatusHistory.objects.filter(
            applicant=applicant,
        ).order_by("-created_at").first()
        if latest_history and latest_history.id == instance.id:
            update_fields = ["updated_at"]
            if instance.new_status and applicant.status_id != instance.new_status_id:
                applicant.status = instance.new_status
                update_fields.append("status")
            if instance.created_at:
                applicant.status_updated_at = instance.created_at
                update_fields.append("status_updated_at")
            applicant.save(update_fields=update_fields)

    def perform_destroy(self, instance):
        applicant = instance.applicant
        instance.delete()
        latest_history = ApplicantStatusHistory.objects.filter(
            applicant=applicant,
        ).order_by("-created_at").first()
        if latest_history and latest_history.new_status:
            applicant.status = latest_history.new_status
            if latest_history.created_at:
                applicant.status_updated_at = latest_history.created_at
            applicant.save(update_fields=["status", "status_updated_at", "updated_at"])

from .serializers import FakeLiveResultSerializer
class FakeLiveResultViewSet(ModelViewSet):
    serializer_class = FakeLiveResultSerializer
    permission_classes = [
        IsAdminOrReadOnly,
    ]
    def get_queryset(self):
        from .models import FakeLiveResult
        return FakeLiveResult.objects.all().select_related("visa", "job", "country", "status")
