/* SPDX-License-Identifier: Apache-2.0 */
/*
 * undenia-filter: asynchronous notifications to the sensor service.
 *
 * Callbacks never block on the service: they copy what they report into a
 * pool buffer and queue a generic work item that sends it with a short
 * timeout. At most UNDENIA_MAX_INFLIGHT notifications are queued; beyond
 * that they are dropped and counted (an attacker hammering a protected file
 * cannot exhaust pool memory). The protection itself never depends on the
 * notification being delivered.
 */

#include "undenia_filter.h"

typedef struct _UNDENIA_WORK {
    PFLT_GENERIC_WORKITEM Item;
    UNDENIA_NOTIFICATION  Message;
} UNDENIA_WORK, *PUNDENIA_WORK;

/* fltKernel.h only declares the pointer type PFLT_GENERIC_WORKITEM_ROUTINE,
 * so the routine is declared with the same signature explicitly. */
_IRQL_requires_max_(PASSIVE_LEVEL)
static VOID FLTAPI UndeniaSendWork(
    _In_ PFLT_GENERIC_WORKITEM Item,
    _In_ PVOID FltObject,
    _In_opt_ PVOID Context);

#ifdef ALLOC_PRAGMA
#pragma alloc_text(PAGE, UndeniaSendWork)
#pragma alloc_text(PAGE, UndeniaWaitForNotifications)
#endif

/*
 * Queues Work; on success the work item routine owns (and frees) it.
 * FltQueueGenericWorkItem keeps Context but does not declare it with
 * __drv_aliasesMem: this helper states the transfer of ownership for the
 * analyzer (C6014 at the caller), hence C28194 here only.
 */
#pragma warning(push)
#pragma warning(disable: 28194)
_IRQL_requires_max_(APC_LEVEL)
static NTSTATUS UndeniaQueueWork(_In_ __drv_aliasesMem PUNDENIA_WORK Work)
{
    return FltQueueGenericWorkItem(Work->Item, Globals.Filter, UndeniaSendWork,
                                   DelayedWorkQueue, Work);
}
#pragma warning(pop)

/* Copies as much of Source as fits at Names[*Used], returns the bytes copied. */
static USHORT UndeniaCopyName(_Inout_ PUNDENIA_NOTIFICATION Message, _Inout_ PULONG Used,
                              _In_opt_ PCUNICODE_STRING Source)
{
    ULONG room;
    ULONG n;
    if (Source == NULL || Source->Buffer == NULL || Source->Length == 0) {
        return 0;
    }
    room = sizeof(Message->Names) - *Used;
    n = min((ULONG)Source->Length, room) & ~1u;
    RtlCopyMemory((PUCHAR)Message->Names + *Used, Source->Buffer, n);
    *Used += n;
    return (USHORT)n;
}

_Use_decl_annotations_
VOID UndeniaNotify(
    UNDENIA_OPERATION Operation,
    HANDLE ProcessId,
    BOOLEAN Blocked,
    ACCESS_MASK DesiredAccess,
    PCUNICODE_STRING Path,
    PCUNICODE_STRING Target)
{
    PUNDENIA_WORK work;
    LARGE_INTEGER now;
    ULONG used = 0;

    if (InterlockedIncrement(&Globals.InFlight) > UNDENIA_MAX_INFLIGHT ||
        InterlockedCompareExchange(&Globals.Unloading, 0, 0) != 0 ||
        Globals.Filter == NULL ||
        InterlockedCompareExchangePointer((PVOID volatile *)&Globals.ClientPort, NULL, NULL) == NULL) {
        InterlockedDecrement(&Globals.InFlight);
        InterlockedIncrement(&Globals.Dropped);
        return;
    }
    work = (PUNDENIA_WORK)ExAllocatePool2(POOL_FLAG_PAGED, sizeof(*work), UNDENIA_TAG);
    if (work == NULL) {
        goto drop;
    }
    work->Item = FltAllocateGenericWorkItem();
    if (work->Item == NULL) {
        ExFreePoolWithTag(work, UNDENIA_TAG);
        goto drop;
    }
    KeQuerySystemTimePrecise(&now);
    work->Message.Version = UNDENIA_PROTOCOL_VERSION;
    work->Message.Operation = (unsigned long)Operation;
    work->Message.ProcessId = HandleToULong(ProcessId);
    work->Message.Blocked = Blocked ? 1 : 0;
    work->Message.Time = now.QuadPart;
    work->Message.DesiredAccess = DesiredAccess;
    work->Message.PathBytes = UndeniaCopyName(&work->Message, &used, Path);
    work->Message.TargetBytes = UndeniaCopyName(&work->Message, &used, Target);

    if (!NT_SUCCESS(UndeniaQueueWork(work))) {
        FltFreeGenericWorkItem(work->Item);
        ExFreePoolWithTag(work, UNDENIA_TAG);
        goto drop;
    }
    return;

drop:
    InterlockedIncrement(&Globals.Dropped);
    InterlockedDecrement(&Globals.InFlight);
}

_Use_decl_annotations_
static VOID FLTAPI UndeniaSendWork(PFLT_GENERIC_WORKITEM Item, PVOID FltObject, PVOID Context)
{
    PUNDENIA_WORK work = (PUNDENIA_WORK)Context;
    LARGE_INTEGER timeout;
    NTSTATUS status;

    UNREFERENCED_PARAMETER(FltObject);
    PAGED_CODE();

    if (work == NULL) {
        /* Never queued without a context; keep the counters consistent. */
        FltFreeGenericWorkItem(Item);
        InterlockedIncrement(&Globals.Dropped);
        InterlockedDecrement(&Globals.InFlight);
        return;
    }

    timeout.QuadPart = -(LONGLONG)UNDENIA_SEND_TIMEOUT_MS * 10 * 1000;
    /* FltSendMessage synchronizes with FltCloseClientPort through the
     * address of the port variable: no lock is held here. */
    status = FltSendMessage(Globals.Filter, &Globals.ClientPort, &work->Message,
                            sizeof(work->Message), NULL, NULL, &timeout);
    if (status != STATUS_SUCCESS) {
        InterlockedIncrement(&Globals.Dropped);
    }
    FltFreeGenericWorkItem(Item);
    ExFreePoolWithTag(work, UNDENIA_TAG);
    InterlockedDecrement(&Globals.InFlight);
}

_Use_decl_annotations_
VOID UndeniaWaitForNotifications(VOID)
{
    LARGE_INTEGER delay;
    PAGED_CODE();
    delay.QuadPart = -10 * 1000 * 10; /* 10 ms */
    while (InterlockedCompareExchange(&Globals.InFlight, 0, 0) > 0) {
        KeDelayExecutionThread(KernelMode, FALSE, &delay);
    }
}
