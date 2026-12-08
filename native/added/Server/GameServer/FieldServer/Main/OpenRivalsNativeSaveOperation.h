#ifndef OPENRIVALS_NATIVE_SAVE_OPERATION_H
#define OPENRIVALS_NATIVE_SAVE_OPERATION_H

#include "OpenRivalsNativeSave.h"
#include "AtumFieldDBManager.h"
#include <vector>

// Two owners: bounded monitor waiter and account FIFO. No worker callback ever
// dereferences a pooled game/monitor socket. Payloads are value snapshots.
struct OpenRivalsNativeSaveOperation
{
    volatile LONG references;
    volatile LONG cancelled;
    HANDLE ready;
    uint32_t generation;
    uint32_t character_uid;
    uint32_t account_uid;
    uint32_t completed;
    bool committed;
    std::vector<DB_QUERY> writes;

    static volatile LONG &Outstanding()
    {
        static volatile LONG count = 0;
        return count;
    }

    static OpenRivalsNativeSaveOperation *Create(uint32_t character, uint32_t account)
    {
        if (InterlockedIncrement(&Outstanding()) > 4)
        {
            InterlockedDecrement(&Outstanding());
            return NULL;
        }
        return new OpenRivalsNativeSaveOperation(character, account);
    }

    OpenRivalsNativeSaveOperation(uint32_t character, uint32_t account)
        : references(1), cancelled(0), ready(CreateEvent(NULL, TRUE, FALSE, NULL)),
          character_uid(character), account_uid(account), completed(0), committed(false)
    {
        static volatile LONG nextGeneration = 0;
        generation = static_cast<uint32_t>(InterlockedIncrement(&nextGeneration));
        if (!generation)
            generation = static_cast<uint32_t>(InterlockedIncrement(&nextGeneration));
    }

    ~OpenRivalsNativeSaveOperation()
    {
        for (size_t i = 0; i < writes.size(); ++i)
        {
            switch (writes[i].enumQuryType)
            {
            case QT_UpdateItemCount:
                delete static_cast<QPARAM_UPDATEITEMCOUNT*>(writes[i].pQueryParam); break;
            case QT_UpdateItemUsingTimeStamp:
                delete static_cast<QPARAM_UPDATE_ITEM_USINGTIMESTAMP*>(writes[i].pQueryParam); break;
            case QT_ChangeExp:
                delete static_cast<QPARAM_CHARACTER_CHANGE_EXP*>(writes[i].pQueryParam); break;
            case QT_SaveCharacterCriticalData:
                delete static_cast<QPARAM_CHARACTER_SAVE_CRITICAL_DATA*>(writes[i].pQueryParam); break;
            default: break;
            }
        }
        if (ready) CloseHandle(ready);
        InterlockedDecrement(&Outstanding());
    }

    void Add(EnumQueryType type, void *parameter)
    {
        DB_QUERY query;
        query.enumQuryType = type;
        query.pQueryParam = parameter;
        query.nCharacterUID = character_uid;
        writes.push_back(query);
    }
    void Retain() { InterlockedIncrement(&references); }
    void Release() { if (InterlockedDecrement(&references) == 0) delete this; }
};

#endif
