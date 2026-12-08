#ifndef OPENRIVALS_NATIVE_SAVE_H
#define OPENRIVALS_NATIVE_SAVE_H

#include <stdint.h>
#include <stddef.h>
#include <string.h>

// Local monitor extension after T_FM_CONNECT. Packed little-endian fields.
// The marker advertises this protocol, not the state of any particular save.
enum
{
    T_FM_OPENRIVALS_NATIVE_SAVE = 0xA3F2,
    T_FM_OPENRIVALS_NATIVE_SAVE_ACK = 0xA3F3,
    OPENRIVALS_NATIVE_SAVE_COMMITTED = 0,
    OPENRIVALS_NATIVE_SAVE_OFFLINE = 1,
    OPENRIVALS_NATIVE_SAVE_UNSUPPORTED = 2,
    OPENRIVALS_NATIVE_SAVE_FAILED = 3,
    OPENRIVALS_NATIVE_SAVE_INVALID_REQUEST = 4,
    OPENRIVALS_NATIVE_SAVE_STALE = 5,
    OPENRIVALS_NATIVE_SAVE_TIMEOUT = 6,
    OPENRIVALS_NATIVE_SAVE_DATABASE = 1,
    OPENRIVALS_NATIVE_SAVE_IDENTITY = 2,
    OPENRIVALS_NATIVE_SAVE_ARENA = 3,
    OPENRIVALS_NATIVE_SAVE_VERSION = 1,
    OPENRIVALS_NATIVE_SAVE_MAX_WRITES = 4096
};

#pragma pack(push, 1)
struct OpenRivalsNativeSaveRequest
{
    uint32_t request_id;
    uint32_t character_uid;
    uint32_t account_uid; // zero means resolve from the live character
};
struct OpenRivalsNativeSaveAck
{
    uint32_t request_id;
    uint32_t character_uid;
    uint32_t account_uid;
    uint32_t generation;
    uint16_t status;
    uint16_t reason;
    uint32_t completed_writes;
    uint32_t version;
};
#pragma pack(pop)

static_assert(sizeof(OpenRivalsNativeSaveRequest) == 12, "native save request layout");
static_assert(sizeof(OpenRivalsNativeSaveAck) == 28, "native save ack layout");
static_assert(offsetof(OpenRivalsNativeSaveAck, status) == 16, "native save status layout");

inline bool OpenRivalsNativeSaveAllowed(bool monitor, bool toolIP, const char *ip)
{
    return monitor && toolIP && ip && strcmp(ip, "127.0.0.1") == 0;
}

inline bool OpenRivalsNativeSaveIdentity(bool online, uint32_t capturedSession,
    uint32_t currentSession, uint32_t expectedCharacter, uint32_t currentCharacter,
    uint32_t expectedAccount, uint32_t currentAccount)
{
    return online && capturedSession && capturedSession == currentSession
        && expectedCharacter && expectedCharacter == currentCharacter
        && expectedAccount && expectedAccount == currentAccount;
}

// Backend owns the transaction and supplies explicit return values for every
// write and COMMIT. Never substitute dispatch success or last diagnostics.
template<class Backend>
bool OpenRivalsNativeSaveTransaction(Backend &db, size_t count, uint32_t &completed)
{
    completed = 0;
    if (!count || count > OPENRIVALS_NATIVE_SAVE_MAX_WRITES || db.Cancelled() || !db.Begin())
        return false;
    for (size_t i = 0; i < count; ++i)
    {
        if (db.Cancelled() || !db.Write(i))
        {
            db.Rollback();
            return false;
        }
        ++completed;
    }
    if (db.Cancelled() || !db.Commit())
    {
        db.Rollback();
        return false;
    }
    return true;
}

#endif
