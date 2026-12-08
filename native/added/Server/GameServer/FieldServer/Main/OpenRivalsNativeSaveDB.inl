// Included by AtumFieldDBManager.cpp; compiled in the existing FieldServer TU.
namespace
{
class OpenRivalsNativeSaveBackend
{
    CAtumFieldDBManager &manager;
    OpenRivalsNativeSaveOperation &operation;
    SQLHENV environment;
    SQLHDBC connection;
    SQLHSTMT statement;

public:
    OpenRivalsNativeSaveBackend(CAtumFieldDBManager &db, OpenRivalsNativeSaveOperation &save)
        : manager(db), operation(save), environment(SQL_NULL_HENV),
          connection(SQL_NULL_HDBC), statement(SQL_NULL_HSTMT) {}

    ~OpenRivalsNativeSaveBackend()
    {
        if (connection != SQL_NULL_HDBC)
            SQLEndTran(SQL_HANDLE_DBC, connection, SQL_ROLLBACK);
        manager.DisconnectDBServer(&environment, &connection, &statement);
    }

    bool Cancelled() { return InterlockedCompareExchange(&operation.cancelled, 0, 0) != 0; }

    bool Begin()
    {
        // Dedicated connection: no transaction/session settings from another
        // query can leak into this operation or back into a gameplay query.
        if (!manager.Connect2DBServer(&environment, &connection, &statement, EN_DBCONN_MANUAL_COMMIT))
            return false;
        SQLUINTEGER mode = SQL_AUTOCOMMIT_ON;
        if (SQLGetConnectAttr(connection, SQL_ATTR_AUTOCOMMIT, &mode, sizeof(mode), NULL) != SQL_SUCCESS
            || mode != SQL_AUTOCOMMIT_OFF)
            return false;
        return SQLSetStmtAttr(statement, SQL_ATTR_QUERY_TIMEOUT,
            reinterpret_cast<SQLPOINTER>(5), 0) == SQL_SUCCESS;
    }

    bool Write(size_t index)
    {
        DB_QUERY &query = operation.writes[index];
        // A copied item may have been traded/deleted while this batch waited.
        // Pin both ownership and existence until COMMIT, not just its item UID.
        char check[512];
        if (query.enumQuryType == QT_UpdateItemCount || query.enumQuryType == QT_UpdateItemUsingTimeStamp)
        {
            const UID64_t item = query.enumQuryType == QT_UpdateItemCount
                ? static_cast<QPARAM_UPDATEITEMCOUNT*>(query.pQueryParam)->ItemUniqueNumber
                : static_cast<QPARAM_UPDATE_ITEM_USINGTIMESTAMP*>(query.pQueryParam)->ItemUniqueNumber;
            sprintf_s(check, "SELECT 1 FROM dbo.td_Store WITH (UPDLOCK,HOLDLOCK) "
                "WHERE UniqueNumber=%I64d AND AccountUniqueNumber=%u AND Possess=%u",
                item, operation.account_uid, operation.character_uid);
        }
        else
            sprintf_s(check, "SELECT 1 FROM dbo.td_Character WITH (UPDLOCK,HOLDLOCK) "
                "WHERE UniqueNumber=%u AND AccountUniqueNumber=%u",
                operation.character_uid, operation.account_uid);
        if (SQLExecDirect(statement, (SQLCHAR*)check, SQL_NTS) != SQL_SUCCESS
            || SQLFetch(statement) != SQL_SUCCESS
            || SQLFetch(statement) != SQL_NO_DATA
            || !OpenRivalsNativeSaveStatement(statement, SQL_SUCCESS, 0))
            return false;
        const bool result = manager.ExecuteNativeSaveWrite(query, statement) != FALSE;
        // The selected QP owns/deletes its copied parameter on every return.
        query.pQueryParam = NULL;
        return result;
    }

    bool Commit()
    {
        // Reject unbalanced procedures or a doomed transaction, including an
        // earlier statement error that a stored procedure tried to swallow.
        // COMMIT result, not QP dispatch or SQL diagnostics, releases the waiter.
        return OpenRivalsNativeSaveCommit(connection, statement) != FALSE;
    }

    void Rollback()
    {
        if (statement != SQL_NULL_HSTMT)
            SQLFreeStmt(statement, SQL_CLOSE);
        if (connection != SQL_NULL_HDBC)
            SQLEndTran(SQL_HANDLE_DBC, connection, SQL_ROLLBACK);
    }
};
}

BOOL CAtumFieldDBManager::ExecuteNativeSaveWrite(DB_QUERY query, SQLHSTMT statement)
{
    switch (query.enumQuryType)
    {
    case QT_UpdateItemCount: return QP_UpdateItemCount(query, statement, TRUE);
    case QT_ChangeExp: return QP_ChangeExp(query, statement, TRUE);
    case QT_UpdateItemUsingTimeStamp: return QP_UpdateItemUsingTimeStamp(query, statement, TRUE);
    case QT_SaveCharacterCriticalData: return QP_SaveCharacterCriticalData(query, statement, TRUE);
    default: return FALSE;
    }
}

void CAtumFieldDBManager::QP_OpenRivals_NativeSave(DB_QUERY query)
{
    OpenRivalsNativeSaveOperation *operation =
        static_cast<OpenRivalsNativeSaveOperation*>(query.pQueryParam);
    {
        OpenRivalsNativeSaveBackend backend(*this, *operation);
        operation->committed = OpenRivalsNativeSaveTransaction(
            backend, operation->writes.size(), operation->completed);
    }
    SetEvent(operation->ready);
    operation->Release();
}
