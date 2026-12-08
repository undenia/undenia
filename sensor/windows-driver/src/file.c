/* SPDX-License-Identifier: Apache-2.0 */
/*
 * undenia-filter: file system callbacks.
 *
 * IRP_MJ_CREATE          deny write, delete, DACL/owner change, overwrite,
 *                        supersede and creation under a protected prefix;
 *                        opens by file id are checked after the open and
 *                        cancelled (the path is only known then).
 * IRP_MJ_SET_INFORMATION deny delete, rename, hard link (source or
 *                        destination protected), truncation, extension and
 *                        attribute changes through handles opened earlier.
 * IRP_MJ_SET_SECURITY    deny security descriptor changes.
 *
 * Read-only access is never filtered, and requests from kernel mode, from
 * the connected sensor service and during maintenance are exempt. The
 * cheap checks (requestor mode, access mask) come first so that the cost
 * for unrelated I/O is a few comparisons: names are only queried for
 * modifying requests.
 */

#include "undenia_filter.h"

#ifndef FileDispositionInformationEx
#define FileDispositionInformationEx ((FILE_INFORMATION_CLASS)64)
#endif
#ifndef FileRenameInformationEx
#define FileRenameInformationEx ((FILE_INFORMATION_CLASS)65)
#endif
#ifndef FileLinkInformationEx
#define FileLinkInformationEx ((FILE_INFORMATION_CLASS)72)
#endif

#define UNDENIA_CTX_CHECK_AFTER_OPEN ((PVOID)(ULONG_PTR)1)

static FLT_PREOP_CALLBACK_STATUS FLTAPI UndeniaPreCreate(
    _Inout_ PFLT_CALLBACK_DATA Data, _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _Flt_CompletionContext_Outptr_ PVOID *CompletionContext);
static FLT_POSTOP_CALLBACK_STATUS FLTAPI UndeniaPostCreate(
    _Inout_ PFLT_CALLBACK_DATA Data, _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _In_opt_ PVOID CompletionContext, _In_ FLT_POST_OPERATION_FLAGS Flags);
static FLT_PREOP_CALLBACK_STATUS FLTAPI UndeniaPreSetInformation(
    _Inout_ PFLT_CALLBACK_DATA Data, _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _Flt_CompletionContext_Outptr_ PVOID *CompletionContext);
static FLT_PREOP_CALLBACK_STATUS FLTAPI UndeniaPreSetSecurity(
    _Inout_ PFLT_CALLBACK_DATA Data, _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _Flt_CompletionContext_Outptr_ PVOID *CompletionContext);

#ifdef ALLOC_PRAGMA
#pragma alloc_text(PAGE, UndeniaPreCreate)
#pragma alloc_text(PAGE, UndeniaPostCreate)
#endif

const FLT_OPERATION_REGISTRATION UndeniaCallbacks[] = {
    { IRP_MJ_CREATE, 0, UndeniaPreCreate, UndeniaPostCreate },
    { IRP_MJ_SET_INFORMATION, FLTFL_OPERATION_REGISTRATION_SKIP_PAGING_IO, UndeniaPreSetInformation, NULL },
    { IRP_MJ_SET_SECURITY, 0, UndeniaPreSetSecurity, NULL },
    { IRP_MJ_OPERATION_END }
};

/* Whether a name is under a protected prefix. */
_IRQL_requires_max_(APC_LEVEL)
static BOOLEAN UndeniaNameProtected(_In_ PCUNICODE_STRING Name)
{
    BOOLEAN hit;
    FltAcquirePushLockShared(&Globals.Lock);
    hit = UndeniaPathIsProtected(Globals.Protected, Name);
    FltReleasePushLock(&Globals.Lock);
    return hit;
}

/* Normalized name of the target of Data (falls back to the opened name).
 * The caller releases it with FltReleaseFileNameInformation. */
_IRQL_requires_max_(APC_LEVEL)
static NTSTATUS UndeniaGetName(_In_ PFLT_CALLBACK_DATA Data, _Outptr_ PFLT_FILE_NAME_INFORMATION *Info)
{
    NTSTATUS status = FltGetFileNameInformation(Data, FLT_FILE_NAME_NORMALIZED | FLT_FILE_NAME_QUERY_DEFAULT, Info);
    if (!NT_SUCCESS(status)) {
        status = FltGetFileNameInformation(Data, FLT_FILE_NAME_OPENED | FLT_FILE_NAME_QUERY_DEFAULT, Info);
    }
    return status;
}

/* Completes Data with STATUS_ACCESS_DENIED and reports it. */
_IRQL_requires_max_(APC_LEVEL)
static FLT_PREOP_CALLBACK_STATUS UndeniaDeny(
    _Inout_ PFLT_CALLBACK_DATA Data,
    _In_ UNDENIA_OPERATION Operation,
    _In_ ACCESS_MASK Access,
    _In_ PCUNICODE_STRING Path,
    _In_opt_ PCUNICODE_STRING Target)
{
    UndeniaNotify(Operation, PsGetCurrentProcessId(), TRUE, Access, Path, Target);
    Data->IoStatus.Status = STATUS_ACCESS_DENIED;
    Data->IoStatus.Information = 0;
    return FLT_PREOP_COMPLETE;
}

_Use_decl_annotations_
static FLT_PREOP_CALLBACK_STATUS FLTAPI UndeniaPreCreate(
    PFLT_CALLBACK_DATA Data, PCFLT_RELATED_OBJECTS FltObjects, PVOID *CompletionContext)
{
    PFLT_FILE_NAME_INFORMATION info = NULL;
    ACCESS_MASK access;
    ULONG options;
    ULONG disposition;
    BOOLEAN modifies;
    FLT_PREOP_CALLBACK_STATUS result = FLT_PREOP_SUCCESS_NO_CALLBACK;
    UNDENIA_OPERATION op;

    UNREFERENCED_PARAMETER(FltObjects);
    PAGED_CODE();
    *CompletionContext = NULL;

    if (Data->RequestorMode == KernelMode ||
        FlagOn(Data->Iopb->OperationFlags, SL_OPEN_PAGING_FILE) ||
        FlagOn(Data->Iopb->TargetFileObject->Flags, FO_VOLUME_OPEN)) {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }
    access = Data->Iopb->Parameters.Create.SecurityContext->DesiredAccess;
    options = Data->Iopb->Parameters.Create.Options & 0x00FFFFFF;
    disposition = (Data->Iopb->Parameters.Create.Options >> 24) & 0xFF;
    modifies = (access & UNDENIA_WRITE_RIGHTS) != 0 || disposition != FILE_OPEN ||
               FlagOn(options, FILE_DELETE_ON_CLOSE);
    if (!modifies || UndeniaIsExempt(Data->RequestorMode)) {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }
    if (FlagOn(options, FILE_OPEN_BY_FILE_ID)) {
        /* The name is a file id until the open completes. */
        *CompletionContext = UNDENIA_CTX_CHECK_AFTER_OPEN;
        return FLT_PREOP_SUCCESS_WITH_CALLBACK;
    }
    if (!NT_SUCCESS(UndeniaGetName(Data, &info))) {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }
    if (UndeniaNameProtected(&info->Name)) {
        if (FlagOn(options, FILE_DELETE_ON_CLOSE) || (access & DELETE) != 0) {
            op = UndeniaOpDelete;
        } else if ((access & (WRITE_DAC | WRITE_OWNER)) != 0) {
            op = UndeniaOpSetSecurity;
        } else {
            op = UndeniaOpWrite;
        }
        result = UndeniaDeny(Data, op, access, &info->Name, NULL);
    }
    FltReleaseFileNameInformation(info);
    return result;
}

_Use_decl_annotations_
static FLT_POSTOP_CALLBACK_STATUS FLTAPI UndeniaPostCreate(
    PFLT_CALLBACK_DATA Data, PCFLT_RELATED_OBJECTS FltObjects, PVOID CompletionContext, FLT_POST_OPERATION_FLAGS Flags)
{
    PFLT_FILE_NAME_INFORMATION info = NULL;
    PAGED_CODE();

    if (CompletionContext != UNDENIA_CTX_CHECK_AFTER_OPEN || FlagOn(Flags, FLTFL_POST_OPERATION_DRAINING) ||
        !NT_SUCCESS(Data->IoStatus.Status) || Data->IoStatus.Status == STATUS_REPARSE) {
        return FLT_POSTOP_FINISHED_PROCESSING;
    }
    if (!NT_SUCCESS(FltGetFileNameInformation(Data, FLT_FILE_NAME_NORMALIZED | FLT_FILE_NAME_QUERY_DEFAULT, &info))) {
        /* The name of an opened file is always available on the local
         * file systems this filter attaches to; nothing to check otherwise. */
        return FLT_POSTOP_FINISHED_PROCESSING;
    }
    if (UndeniaNameProtected(&info->Name)) {
        FltCancelFileOpen(FltObjects->Instance, FltObjects->FileObject);
        Data->IoStatus.Status = STATUS_ACCESS_DENIED;
        Data->IoStatus.Information = 0;
        UndeniaNotify(UndeniaOpWrite, PsGetCurrentProcessId(), TRUE,
                      Data->Iopb->Parameters.Create.SecurityContext->DesiredAccess, &info->Name, NULL);
    }
    FltReleaseFileNameInformation(info);
    return FLT_POSTOP_FINISHED_PROCESSING;
}

_Use_decl_annotations_
static FLT_PREOP_CALLBACK_STATUS FLTAPI UndeniaPreSetInformation(
    PFLT_CALLBACK_DATA Data, PCFLT_RELATED_OBJECTS FltObjects, PVOID *CompletionContext)
{
    FILE_INFORMATION_CLASS cls = Data->Iopb->Parameters.SetFileInformation.FileInformationClass;
    PFLT_FILE_NAME_INFORMATION source = NULL;
    PFLT_FILE_NAME_INFORMATION dest = NULL;
    FLT_PREOP_CALLBACK_STATUS result = FLT_PREOP_SUCCESS_NO_CALLBACK;
    UNDENIA_OPERATION op;
    BOOLEAN hit;

    *CompletionContext = NULL;
    switch (cls) {
    case FileDispositionInformation:
    case FileDispositionInformationEx:
        op = UndeniaOpDelete;
        break;
    case FileRenameInformation:
    case FileRenameInformationEx:
    case FileLinkInformation:
    case FileLinkInformationEx:
        op = UndeniaOpRename;
        break;
    case FileEndOfFileInformation:
    case FileAllocationInformation:
    case FileValidDataLengthInformation:
    case FileShortNameInformation:
        op = UndeniaOpWrite;
        break;
    case FileBasicInformation:
        op = UndeniaOpSetSecurity;
        break;
    default:
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }
    if (UndeniaIsExempt(Data->RequestorMode)) {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }
    /* Name queries need IRQL <= APC_LEVEL; this pre-operation is called at
     * PASSIVE_LEVEL or APC_LEVEL for non-paging I/O. */
    if (KeGetCurrentIrql() > APC_LEVEL || !NT_SUCCESS(UndeniaGetName(Data, &source))) {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }
    hit = UndeniaNameProtected(&source->Name);
    if (op == UndeniaOpRename) {
        /* FILE_RENAME_INFORMATION and FILE_LINK_INFORMATION share their
         * layout; the buffer was captured by the I/O manager. */
        PFILE_RENAME_INFORMATION ri = (PFILE_RENAME_INFORMATION)Data->Iopb->Parameters.SetFileInformation.InfoBuffer;
        ULONG len = Data->Iopb->Parameters.SetFileInformation.Length;
        if (ri != NULL && len >= FIELD_OFFSET(FILE_RENAME_INFORMATION, FileName) &&
            ri->FileNameLength <= len - FIELD_OFFSET(FILE_RENAME_INFORMATION, FileName) &&
            NT_SUCCESS(FltGetDestinationFileNameInformation(
                FltObjects->Instance, FltObjects->FileObject, ri->RootDirectory, ri->FileName,
                ri->FileNameLength, FLT_FILE_NAME_NORMALIZED | FLT_FILE_NAME_QUERY_DEFAULT, &dest))) {
            hit = hit || UndeniaNameProtected(&dest->Name);
        }
    }
    if (hit) {
        result = UndeniaDeny(Data, op, 0, &source->Name, dest != NULL ? &dest->Name : NULL);
    }
    if (dest != NULL) {
        FltReleaseFileNameInformation(dest);
    }
    FltReleaseFileNameInformation(source);
    return result;
}

_Use_decl_annotations_
static FLT_PREOP_CALLBACK_STATUS FLTAPI UndeniaPreSetSecurity(
    PFLT_CALLBACK_DATA Data, PCFLT_RELATED_OBJECTS FltObjects, PVOID *CompletionContext)
{
    PFLT_FILE_NAME_INFORMATION info = NULL;
    FLT_PREOP_CALLBACK_STATUS result = FLT_PREOP_SUCCESS_NO_CALLBACK;

    UNREFERENCED_PARAMETER(FltObjects);
    *CompletionContext = NULL;
    if (UndeniaIsExempt(Data->RequestorMode) || KeGetCurrentIrql() > APC_LEVEL ||
        !NT_SUCCESS(UndeniaGetName(Data, &info))) {
        return FLT_PREOP_SUCCESS_NO_CALLBACK;
    }
    if (UndeniaNameProtected(&info->Name)) {
        result = UndeniaDeny(Data, UndeniaOpSetSecurity, 0, &info->Name, NULL);
    }
    FltReleaseFileNameInformation(info);
    return result;
}
