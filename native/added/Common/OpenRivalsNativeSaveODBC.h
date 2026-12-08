#ifndef OPENRIVALS_NATIVE_SAVE_ODBC_H
#define OPENRIVALS_NATIVE_SAVE_ODBC_H

#include <sql.h>
#include <sqlext.h>

// SQL errors can arrive on SQLMoreResults after an initially successful UPDATE.
// Check every result and affected-row count; reject warnings conservatively.
// Always close/unbind before copied parameter buffers can be destroyed.
inline BOOL OpenRivalsNativeSaveStatement(SQLHSTMT statement, RETCODE result, SQLLEN minimumRows)
{
    SQLLEN rows = 0;
    bool ok = result == SQL_SUCCESS;
    unsigned int results = 0;
    while (ok)
    {
        SQLLEN changed = 0;
        if (++results > 256 || SQLRowCount(statement, &changed) != SQL_SUCCESS)
        {
            ok = false;
            break;
        }
        if (changed > 0) rows += changed;
        result = SQLMoreResults(statement);
        if (result == SQL_NO_DATA) break;
        if (result != SQL_SUCCESS) ok = false;
    }
    if (SQLFreeStmt(statement, SQL_CLOSE) != SQL_SUCCESS) ok = false;
    if (SQLFreeStmt(statement, SQL_RESET_PARAMS) != SQL_SUCCESS) ok = false;
    return ok && rows >= minimumRows;
}

inline BOOL OpenRivalsNativeSaveCommit(SQLHDBC connection, SQLHSTMT statement)
{
    const char *check = "SELECT CASE WHEN @@TRANCOUNT = 1 AND XACT_STATE() = 1 THEN 1 ELSE 0 END";
    if (SQLExecDirect(statement, (SQLCHAR*)check, SQL_NTS) != SQL_SUCCESS)
        return FALSE;
    SQLINTEGER valid = 0;
    SQLLEN indicator = 0;
    if (SQLFetch(statement) != SQL_SUCCESS
        || SQLGetData(statement, 1, SQL_C_SLONG, &valid, sizeof(valid), &indicator) != SQL_SUCCESS
        || indicator == SQL_NULL_DATA || valid != 1
        || SQLFetch(statement) != SQL_NO_DATA
        || !OpenRivalsNativeSaveStatement(statement, SQL_SUCCESS, 0))
        return FALSE;
    return SQLEndTran(SQL_HANDLE_DBC, connection, SQL_COMMIT) == SQL_SUCCESS;
}

#endif
