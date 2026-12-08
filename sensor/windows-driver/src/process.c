/* SPDX-License-Identifier: Apache-2.0 */
/*
 * undenia-filter: protection of the sensor service process.
 *
 * An object pre-operation callback strips terminate, suspend/resume, thread
 * creation, memory write/operation, handle duplication, set-information and
 * DACL/owner rights from every user-mode handle opened or duplicated to the
 * connected service process by another process. The service can still be
 * stopped through the Service Control Manager (which asks it to stop), and
 * the kernel can always terminate it (system shutdown).
 *
 * Known trade-off: if the service ever hangs on stop, services.exe cannot
 * terminate it either; it is then stopped at the next reboot.
 *
 * ObRegisterCallbacks requires the driver image to be linked with
 * /INTEGRITYCHECK and to carry a valid signature (test signing in
 * development).
 */

#include "undenia_filter.h"

static OB_PREOP_CALLBACK_STATUS UndeniaPreProcessHandle(
    _In_ PVOID RegistrationContext,
    _Inout_ POB_PRE_OPERATION_INFORMATION Info);

#ifdef ALLOC_PRAGMA
#pragma alloc_text(PAGE, UndeniaRegisterProcessProtection)
#pragma alloc_text(PAGE, UndeniaUnregisterProcessProtection)
#endif

_Use_decl_annotations_
static OB_PREOP_CALLBACK_STATUS UndeniaPreProcessHandle(PVOID RegistrationContext, POB_PRE_OPERATION_INFORMATION Info)
{
    HANDLE target;
    HANDLE caller;
    HANDLE service;
    PACCESS_MASK access;
    ACCESS_MASK requested;

    UNREFERENCED_PARAMETER(RegistrationContext);

    if (Info->KernelHandle || Info->ObjectType != *PsProcessType) {
        return OB_PREOP_SUCCESS;
    }
    target = PsGetProcessId((PEPROCESS)Info->Object);
    caller = PsGetCurrentProcessId();

    FltAcquirePushLockShared(&Globals.Lock);
    service = Globals.ServicePid;
    FltReleasePushLock(&Globals.Lock);

    if (service == NULL || target != service || caller == service) {
        return OB_PREOP_SUCCESS;
    }
    if (Info->Operation == OB_OPERATION_HANDLE_CREATE) {
        access = &Info->Parameters->CreateHandleInformation.DesiredAccess;
    } else {
        access = &Info->Parameters->DuplicateHandleInformation.DesiredAccess;
    }
    requested = *access & UNDENIA_DANGEROUS_PROCESS_RIGHTS;
    if (requested == 0) {
        return OB_PREOP_SUCCESS;
    }
    *access &= ~UNDENIA_DANGEROUS_PROCESS_RIGHTS;
    /* Report attempts to terminate, suspend or write into the service.
     * Other rights (e.g. csrss duplicating handles) are stripped silently
     * to avoid noise. */
    if ((requested & (PROCESS_TERMINATE | PROCESS_SUSPEND_RESUME | PROCESS_VM_WRITE | PROCESS_CREATE_THREAD)) != 0) {
        UndeniaNotify(UndeniaOpProcessAccess, caller, TRUE, requested, NULL, NULL);
    }
    return OB_PREOP_SUCCESS;
}

_Use_decl_annotations_
NTSTATUS UndeniaRegisterProcessProtection(VOID)
{
    OB_OPERATION_REGISTRATION op;
    OB_CALLBACK_REGISTRATION reg;

    PAGED_CODE();
    RtlZeroMemory(&op, sizeof(op));
    RtlZeroMemory(&reg, sizeof(reg));
    op.ObjectType = PsProcessType;
    op.Operations = OB_OPERATION_HANDLE_CREATE | OB_OPERATION_HANDLE_DUPLICATE;
    op.PreOperation = UndeniaPreProcessHandle;
    op.PostOperation = NULL;
    reg.Version = OB_FLT_REGISTRATION_VERSION;
    reg.OperationRegistrationCount = 1;
    RtlInitUnicodeString(&reg.Altitude, UNDENIA_ALTITUDE);
    reg.RegistrationContext = NULL;
    reg.OperationRegistration = &op;
    return ObRegisterCallbacks(&reg, &Globals.ObHandle);
}

_Use_decl_annotations_
VOID UndeniaUnregisterProcessProtection(VOID)
{
    PAGED_CODE();
    if (Globals.ObHandle != NULL) {
        ObUnRegisterCallbacks(Globals.ObHandle);
        Globals.ObHandle = NULL;
    }
}
