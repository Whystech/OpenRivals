// Included by FieldIOCPSocket.cpp; no worker retains either socket pointer.
namespace
{
class OpenRivalsNativeSaveTryLock
{
    CRITICAL_SECTION *section;
    bool locked;
public:
    OpenRivalsNativeSaveTryLock(CRITICAL_SECTION *value, bool enabled = true)
        : section(value), locked(enabled && TryEnterCriticalSection(value) != FALSE) {}
    ~OpenRivalsNativeSaveTryLock() { if (locked) LeaveCriticalSection(section); }
    operator bool() const { return locked; }
};
}

ProcessResult CFieldIOCPSocket::Process_FM_OPENRIVALS_NATIVE_SAVE(
    const char* pPacket, int nLength, int &nBytesUsed)
{
    CMTAutoCriticalSection monitorLife(m_mtCritSecForClose.GetCriticalSectionPtr());
    if (!IsUsing() || !OpenRivalsNativeSaveAllowed(m_PeerSocketType == ST_MONITOR_SERVER,
            g_pFieldGlobal->CheckAllowedToolIP(GetPeerIP()) != FALSE, GetPeerIP()))
        return RES_RETURN_FALSE;

    OpenRivalsNativeSaveRequest request = {};
    OpenRivalsNativeSaveAck ack = {};
    ack.version = OPENRIVALS_NATIVE_SAVE_VERSION;
    ack.status = OPENRIVALS_NATIVE_SAVE_INVALID_REQUEST;
    const bool valid = nBytesUsed >= 0 && nLength >= nBytesUsed
        && nLength - nBytesUsed == sizeof(request);
    if (valid) memcpy(&request, pPacket + nBytesUsed, sizeof(request));
    nBytesUsed = nLength;
    ack.request_id = request.request_id;
    ack.character_uid = request.character_uid;

    if (valid && request.character_uid && request.request_id)
    {
        ack.status = OPENRIVALS_NATIVE_SAVE_OFFLINE;
        CFieldIOCPSocket *player = NULL;
        LONG session = 0;
        {
            mt_auto_lock registry(&ms_pFieldIOCP->m_mapCharacterUniqueNumber);
            player = ms_pFieldIOCP->m_mapCharacterUniqueNumber.findLock(request.character_uid);
            if (player) session = InterlockedCompareExchange(&player->m_nativeSaveSession, 0, 0);
        }
        if (player && player != this)
        {
            ack.status = OPENRIVALS_NATIVE_SAVE_STALE;
            ack.reason = OPENRIVALS_NATIVE_SAVE_IDENTITY;
            OpenRivalsNativeSaveOperation *operation = NULL;
            {
                // Never wait on close while holding the registry (logout removes
                // its entry). Try-lock also avoids inversion with legacy item
                // operations that can request Close while owning an item lock.
                OpenRivalsNativeSaveTryLock life(player->m_mtCritSecForClose.GetCriticalSectionPtr());
                OpenRivalsNativeSaveTryLock gameEnd(player->m_mtCritSecForGameEndRoutine.GetCriticalSectionPtr(), life);
                OpenRivalsNativeSaveTryLock items(&player->m_ItemManager.m_mapItemGeneral.m_lock, gameEnd);
                if (items && InterlockedCompareExchange(&player->m_nativeSaveSession, 0, 0) == session && player->IsValidCharacter(FALSE)
                    && player->m_character.CharacterUniqueNumber == request.character_uid)
                {
                    ack.account_uid = player->m_character.AccountUniqueNumber;
                    ack.status = OPENRIVALS_NATIVE_SAVE_FAILED;
                    ack.reason = OPENRIVALS_NATIVE_SAVE_DATABASE;
                    if (request.account_uid && request.account_uid != ack.account_uid)
                    {
                        ack.status = OPENRIVALS_NATIVE_SAVE_STALE;
                        ack.reason = OPENRIVALS_NATIVE_SAVE_IDENTITY;
                    }
                    else if (g_pFieldGlobal->IsArenaServer())
                    {
                        ack.status = OPENRIVALS_NATIVE_SAVE_UNSUPPORTED;
                        ack.reason = OPENRIVALS_NATIVE_SAVE_ARENA;
                    }
#ifdef S_DIRECT_DB_ITEM_INSERT_SECURITY_HSKIM
                    // This optional build also needs transactional checksum
                    // writes. Do not silently omit those dependent writes.
                    else
                        ack.status = OPENRIVALS_NATIVE_SAVE_UNSUPPORTED;
#else
                    else
                    {
                        operation = OpenRivalsNativeSaveOperation::Create(request.character_uid, ack.account_uid);
                        if (operation)
                        {
                            if (!operation->ready || !player->CharacterSaveCriticalData(FALSE, operation)
                                || operation->writes.size() > OPENRIVALS_NATIVE_SAVE_MAX_WRITES)
                            {
                                operation->Release();
                                operation = NULL;
                            }
                            else
                            {
                                ack.generation = operation->generation;
                                operation->Retain(); // FIFO owns the copied batch until completion.
                                ms_pFieldIOCP->m_pAtumDBManager->MakeAndEnqueueQuery(
                                    QT_OpenRivals_NativeSave, NULL, ack.account_uid, operation);
                            }
                        }
                    }
#endif
                }
            }
            if (operation)
            {
                const DWORD result = WaitForSingleObject(operation->ready, 10000);
                if (result != WAIT_OBJECT_0)
                {
                    InterlockedExchange(&operation->cancelled, 1);
                    ack.status = OPENRIVALS_NATIVE_SAVE_TIMEOUT;
                }
                else
                {
                    ack.completed_writes = operation->completed;
                    // Completion alone is insufficient if this pooled socket
                    // disconnected, changed character or re-entered gameplay.
                    OpenRivalsNativeSaveTryLock life(player->m_mtCritSecForClose.GetCriticalSectionPtr());
                    OpenRivalsNativeSaveTryLock gameEnd(player->m_mtCritSecForGameEndRoutine.GetCriticalSectionPtr(), life);
                    if (!gameEnd || !OpenRivalsNativeSaveIdentity(player->IsValidCharacter(FALSE) != FALSE,
                        static_cast<uint32_t>(session),
                        static_cast<uint32_t>(InterlockedCompareExchange(&player->m_nativeSaveSession, 0, 0)),
                        request.character_uid, player->m_character.CharacterUniqueNumber,
                        ack.account_uid, player->m_character.AccountUniqueNumber))
                    {
                        ack.status = OPENRIVALS_NATIVE_SAVE_STALE;
                        ack.reason = OPENRIVALS_NATIVE_SAVE_IDENTITY;
                    }
                    else if (operation->committed && operation->completed == operation->writes.size())
                    {
                        ack.status = OPENRIVALS_NATIVE_SAVE_COMMITTED;
                        ack.reason = 0;
                    }
                }
                operation->Release();
            }
        }
    }

    static volatile LONG markerLogged = 0;
    if (InterlockedCompareExchange(&markerLogged, 1, 0) == 0)
        g_pFieldGlobal->WriteSystemLogEX(FALSE, "[Notify] OPENRIVALS_NATIVE_SAVE_COMMIT_V1\r\n");
    const uint16_t type = T_FM_OPENRIVALS_NATIVE_SAVE_ACK;
    char packet[sizeof(type) + sizeof(ack)];
    memcpy(packet, &type, sizeof(type));
    memcpy(packet + sizeof(type), &ack, sizeof(ack));
    SendAddData(packet, sizeof(packet));
    return RES_RETURN_TRUE;
}
