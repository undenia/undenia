/* SPDX-License-Identifier: Apache-2.0 */
/*
 * undenia-filter: communication port with the sensor service.
 *
 * Security of the port:
 *  - its security descriptor grants access to SYSTEM only (the service runs
 *    as LocalSystem; administrators cannot connect without first becoming
 *    SYSTEM);
 *  - one connection at a time;
 *  - the connecting process must run the image named by the
 *    ServiceImagePath parameter (written by the installer);
 *  - commands are copied out of the caller's buffer under SEH before being
 *    validated.
 */

#include "undenia_filter.h"

static NTSTATUS FLTAPI UndeniaConnect(
    _In_ PFLT_PORT ClientPort,
    _In_opt_ PVOID ServerPortCookie,
    _In_reads_bytes_opt_(SizeOfContext) PVOID ConnectionContext,
    _In_ ULONG SizeOfContext,
    _Outptr_result_maybenull_ PVOID *ConnectionPortCookie);

static VOID FLTAPI UndeniaDisconnect(_In_opt_ PVOID ConnectionCookie);

static NTSTATUS FLTAPI UndeniaMessage(
    _In_opt_ PVOID PortCookie,
    _In_reads_bytes_opt_(InputBufferLength) PVOID InputBuffer,
    _In_ ULONG InputBufferLength,
    _Out_writes_bytes_to_opt_(OutputBufferLength, *ReturnOutputBufferLength) PVOID OutputBuffer,
    _In_ ULONG OutputBufferLength,
    _Out_ PULONG ReturnOutputBufferLength);

#ifdef ALLOC_PRAGMA
#pragma alloc_text(PAGE, UndeniaCreatePort)
#pragma alloc_text(PAGE, UndeniaClosePort)
#pragma alloc_text(PAGE, UndeniaConnect)
#pragma alloc_text(PAGE, UndeniaDisconnect)
#pragma alloc_text(PAGE, UndeniaMessage)
#endif

_Use_decl_annotations_
NTSTATUS UndeniaCreatePort(VOID)
{
    UNICODE_STRING name = RTL_CONSTANT_STRING(UNDENIA_PORT_NAME);
    OBJECT_ATTRIBUTES oa;
    SECURITY_DESCRIPTOR sd;
    PACL acl = NULL;
    ULONG aclSize;
    NTSTATUS status;

    PAGED_CODE();

    aclSize = sizeof(ACL) + FIELD_OFFSET(ACCESS_ALLOWED_ACE, SidStart) + RtlLengthSid(SeExports->SeLocalSystemSid);
    acl = (PACL)ExAllocatePool2(POOL_FLAG_PAGED, aclSize, UNDENIA_TAG);
    if (acl == NULL) {
        return STATUS_INSUFFICIENT_RESOURCES;
    }
    status = RtlCreateAcl(acl, aclSize, ACL_REVISION);
    if (NT_SUCCESS(status)) {
        status = RtlAddAccessAllowedAce(acl, ACL_REVISION, FLT_PORT_ALL_ACCESS, SeExports->SeLocalSystemSid);
    }
    if (NT_SUCCESS(status)) {
        status = RtlCreateSecurityDescriptor(&sd, SECURITY_DESCRIPTOR_REVISION);
    }
    if (NT_SUCCESS(status)) {
        status = RtlSetDaclSecurityDescriptor(&sd, TRUE, acl, FALSE);
    }
    if (NT_SUCCESS(status)) {
        InitializeObjectAttributes(&oa, &name, OBJ_KERNEL_HANDLE | OBJ_CASE_INSENSITIVE, NULL, &sd);
        /* The object manager copies the descriptor: the ACL can be freed
         * once the port exists. */
        status = FltCreateCommunicationPort(Globals.Filter, &Globals.ServerPort, &oa, NULL,
                                            UndeniaConnect, UndeniaDisconnect, UndeniaMessage, 1);
    }
    ExFreePoolWithTag(acl, UNDENIA_TAG);
    return status;
}

_Use_decl_annotations_
VOID UndeniaClosePort(VOID)
{
    PAGED_CODE();
    if (Globals.ServerPort != NULL) {
        /* Closing the server port disconnects the client (DisconnectNotify). */
        FltCloseCommunicationPort(Globals.ServerPort);
        Globals.ServerPort = NULL;
    }
}

/* NT name of the file at the Win32 path Win32Path (pool string). */
_IRQL_requires_max_(PASSIVE_LEVEL)
static NTSTATUS UndeniaResolveImage(_In_ PCUNICODE_STRING Win32Path, _Out_ POBJECT_NAME_INFORMATION *Name)
{
    static const WCHAR prefix[] = L"\\??\\";
    UNICODE_STRING path;
    OBJECT_ATTRIBUTES oa;
    IO_STATUS_BLOCK iosb;
    HANDLE file = NULL;
    PFILE_OBJECT fo = NULL;
    POBJECT_NAME_INFORMATION info = NULL;
    ULONG size = sizeof(OBJECT_NAME_INFORMATION) + (UNDENIA_MAX_NAME_CHARS + 64) * sizeof(WCHAR);
    ULONG got = 0;
    NTSTATUS status;

    *Name = NULL;
    path.MaximumLength = (USHORT)(sizeof(prefix) + Win32Path->Length);
    path.Length = 0;
    path.Buffer = (PWCH)ExAllocatePool2(POOL_FLAG_PAGED, path.MaximumLength, UNDENIA_TAG);
    if (path.Buffer == NULL) {
        return STATUS_INSUFFICIENT_RESOURCES;
    }
    RtlAppendUnicodeToString(&path, prefix);
    RtlAppendUnicodeStringToString(&path, Win32Path);

    InitializeObjectAttributes(&oa, &path, OBJ_KERNEL_HANDLE | OBJ_CASE_INSENSITIVE, NULL, NULL);
    status = ZwCreateFile(&file, FILE_READ_ATTRIBUTES | SYNCHRONIZE, &oa, &iosb, NULL, FILE_ATTRIBUTE_NORMAL,
                          FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, FILE_OPEN,
                          FILE_NON_DIRECTORY_FILE | FILE_SYNCHRONOUS_IO_NONALERT, NULL, 0);
    ExFreePoolWithTag(path.Buffer, UNDENIA_TAG);
    if (!NT_SUCCESS(status)) {
        return status;
    }
    status = ObReferenceObjectByHandle(file, 0, *IoFileObjectType, KernelMode, (PVOID *)&fo, NULL);
    if (NT_SUCCESS(status)) {
        info = (POBJECT_NAME_INFORMATION)ExAllocatePool2(POOL_FLAG_PAGED, size, UNDENIA_TAG);
        if (info == NULL) {
            status = STATUS_INSUFFICIENT_RESOURCES;
        } else {
            status = ObQueryNameString(fo, info, size, &got);
            if (!NT_SUCCESS(status)) {
                ExFreePoolWithTag(info, UNDENIA_TAG);
                info = NULL;
            }
        }
        ObDereferenceObject(fo);
    }
    ZwClose(file);
    *Name = info;
    return status;
}

/* Whether the current process runs the configured service image. */
_IRQL_requires_max_(PASSIVE_LEVEL)
static BOOLEAN UndeniaCallerIsService(VOID)
{
    PUNICODE_STRING image = NULL;
    POBJECT_NAME_INFORMATION expected = NULL;
    BOOLEAN ok = FALSE;

    if (Globals.ServiceImage.Length == 0) {
#ifdef UNDENIA_DEV_UNLOADABLE
        return TRUE; /* development: any SYSTEM process */
#else
        return FALSE; /* fail closed */
#endif
    }
    if (!NT_SUCCESS(UndeniaResolveImage(&Globals.ServiceImage, &expected))) {
        return FALSE;
    }
    if (NT_SUCCESS(SeLocateProcessImageName(PsGetCurrentProcess(), &image))) {
        ok = RtlEqualUnicodeString(image, &expected->Name, TRUE);
        ExFreePool(image); /* allocated by the system */
    }
    ExFreePoolWithTag(expected, UNDENIA_TAG);
    return ok;
}

_Use_decl_annotations_
static NTSTATUS FLTAPI UndeniaConnect(
    PFLT_PORT ClientPort,
    PVOID ServerPortCookie,
    PVOID ConnectionContext,
    ULONG SizeOfContext,
    PVOID *ConnectionPortCookie)
{
    UNREFERENCED_PARAMETER(ServerPortCookie);
    UNREFERENCED_PARAMETER(ConnectionContext);
    UNREFERENCED_PARAMETER(SizeOfContext);
    PAGED_CODE();

    *ConnectionPortCookie = NULL;
    if (!UndeniaCallerIsService()) {
        return STATUS_ACCESS_DENIED;
    }
    FltAcquirePushLockExclusive(&Globals.Lock);
    Globals.ClientPort = ClientPort;
    Globals.ServicePid = PsGetCurrentProcessId();
    Globals.Maintenance = FALSE;
    FltReleasePushLock(&Globals.Lock);
    return STATUS_SUCCESS;
}

_Use_decl_annotations_
static VOID FLTAPI UndeniaDisconnect(PVOID ConnectionCookie)
{
    UNREFERENCED_PARAMETER(ConnectionCookie);
    PAGED_CODE();

    FltAcquirePushLockExclusive(&Globals.Lock);
    Globals.ServicePid = NULL;
    FltReleasePushLock(&Globals.Lock);
    /* Synchronizes with FltSendMessage callers and sets the port to NULL. */
    FltCloseClientPort(Globals.Filter, &Globals.ClientPort);
}

/*
 * Exception filter for the probe and copy of a user-mode buffer: handles the
 * exceptions that an invalid, unaligned, guard or paged-out user address
 * raises, and lets any other exception (a bug in this driver) propagate.
 */
static LONG UndeniaUserBufferFilter(_In_ NTSTATUS Code)
{
    switch (Code) {
    case STATUS_ACCESS_VIOLATION:
    case STATUS_DATATYPE_MISALIGNMENT:
    case STATUS_GUARD_PAGE_VIOLATION:
    case STATUS_IN_PAGE_ERROR:
        return EXCEPTION_EXECUTE_HANDLER;
    default:
        return EXCEPTION_CONTINUE_SEARCH;
    }
}

_Use_decl_annotations_
static NTSTATUS FLTAPI UndeniaMessage(
    PVOID PortCookie,
    PVOID InputBuffer,
    ULONG InputBufferLength,
    PVOID OutputBuffer,
    ULONG OutputBufferLength,
    PULONG ReturnOutputBufferLength)
{
    PUNDENIA_COMMAND cmd = NULL;
    NTSTATUS status = STATUS_SUCCESS;

    UNREFERENCED_PARAMETER(PortCookie);
    UNREFERENCED_PARAMETER(OutputBuffer);
    UNREFERENCED_PARAMETER(OutputBufferLength);
    PAGED_CODE();

    *ReturnOutputBufferLength = 0;
    if (InputBuffer == NULL || InputBufferLength < UNDENIA_COMMAND_HEADER_BYTES ||
        InputBufferLength > UNDENIA_MAX_COMMAND_BYTES) {
        return STATUS_INVALID_PARAMETER;
    }
    cmd = (PUNDENIA_COMMAND)ExAllocatePool2(POOL_FLAG_PAGED, InputBufferLength, UNDENIA_TAG);
    if (cmd == NULL) {
        return STATUS_INSUFFICIENT_RESOURCES;
    }
    /* The buffer belongs to the user-mode caller: probe and copy under SEH,
     * then only use the copy (no double fetch). */
    __try {
        if (ExGetPreviousMode() != KernelMode) {
            ProbeForRead(InputBuffer, InputBufferLength, 1);
        }
        RtlCopyMemory(cmd, InputBuffer, InputBufferLength);
    } __except (UndeniaUserBufferFilter(GetExceptionCode())) {
        status = GetExceptionCode();
    }
    if (!NT_SUCCESS(status)) {
        goto out;
    }
    if (cmd->Version != UNDENIA_PROTOCOL_VERSION || cmd->Reserved != 0 ||
        cmd->DataBytes > InputBufferLength - UNDENIA_COMMAND_HEADER_BYTES) {
        status = STATUS_INVALID_PARAMETER;
        goto out;
    }
    switch (cmd->Command) {
    case UndeniaCmdSetProtectedPaths: {
        PUNDENIA_PATH_LIST list = NULL;
        status = UndeniaPathListFromMultiSz((const WCHAR *)cmd->Data, cmd->DataBytes, &list);
        if (NT_SUCCESS(status)) {
            UndeniaReplaceProtected(list);
        }
        break;
    }
    case UndeniaCmdEnterMaintenance:
        FltAcquirePushLockExclusive(&Globals.Lock);
        Globals.Maintenance = TRUE;
        FltReleasePushLock(&Globals.Lock);
        DbgPrintEx(DPFLTR_IHVDRIVER_ID, DPFLTR_INFO_LEVEL, "undenia-filter: maintenance mode\n");
        break;
    case UndeniaCmdPing:
        break;
    default:
        status = STATUS_INVALID_PARAMETER;
        break;
    }
out:
    ExFreePoolWithTag(cmd, UNDENIA_TAG);
    return status;
}
