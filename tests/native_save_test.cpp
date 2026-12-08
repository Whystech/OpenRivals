#include "..\source\Common\OpenRivalsNativeSave.h"
#include <assert.h>
#include <stdio.h>
#include <vector>

#ifdef OPENRIVALS_TEST_ODBC
#include <windows.h>
#include "..\source\Common\OpenRivalsNativeSaveODBC.h"
#endif

struct FakeDB
{
    int failWrite, writes, begins, commits, rollbacks, cancelAfter;
    bool beginOK, commitOK, cancelled;
    FakeDB() : failWrite(-1), writes(0), begins(0), commits(0), rollbacks(0),
        cancelAfter(-1), beginOK(true), commitOK(true), cancelled(false) {}
    bool Cancelled() { return cancelled || (cancelAfter >= 0 && writes >= cancelAfter); }
    bool Begin() { ++begins; return beginOK; }
    bool Write(size_t index) { ++writes; return static_cast<int>(index) != failWrite; }
    bool Commit() { ++commits; return commitOK; }
    void Rollback() { ++rollbacks; }
};

static void TestBarrier()
{
    uint32_t completed;
    FakeDB success;
    assert(OpenRivalsNativeSaveTransaction(success, 6, completed));
    assert(completed == 6 && success.commits == 1 && !success.rollbacks);
    for (int fail = 0; fail != 6; ++fail)
    {
        FakeDB db;
        db.failWrite = fail;
        assert(!OpenRivalsNativeSaveTransaction(db, 6, completed));
        assert(completed == static_cast<uint32_t>(fail));
        assert(db.writes == fail + 1 && !db.commits && db.rollbacks == 1);
        // A retry resends the full snapshot, never only its uncommitted suffix.
        FakeDB retry;
        assert(OpenRivalsNativeSaveTransaction(retry, 6, completed));
        assert(completed == 6 && retry.writes == 6);
    }
    FakeDB commitFailure;
    commitFailure.commitOK = false;
    assert(!OpenRivalsNativeSaveTransaction(commitFailure, 6, completed));
    assert(completed == 6 && commitFailure.commits == 1 && commitFailure.rollbacks == 1);
    for (int cancel = 0; cancel != 7; ++cancel)
    {
        FakeDB db;
        db.cancelAfter = cancel;
        assert(!OpenRivalsNativeSaveTransaction(db, 6, completed));
        assert(!db.commits);
    }
    FakeDB beginFailure;
    beginFailure.beginOK = false;
    assert(!OpenRivalsNativeSaveTransaction(beginFailure, 6, completed));
    assert(!beginFailure.writes && !beginFailure.commits);
    FakeDB invalid;
    assert(!OpenRivalsNativeSaveTransaction(invalid, 0, completed));
    assert(!OpenRivalsNativeSaveTransaction(invalid, 4097, completed));
    assert(!invalid.begins);
}

#ifdef OPENRIVALS_TEST_ODBC
struct TestSQL
{
    SQLHDBC connection;
    SQLHSTMT statement;
    std::vector<const char*> queries;
    bool Cancelled() { return false; }
    bool Begin() { return true; } // AUTOCOMMIT_OFF, verified by the fixture.
    bool Write(size_t index)
    {
        RETCODE result = SQLExecDirect(statement, (SQLCHAR*)queries[index], SQL_NTS);
        return OpenRivalsNativeSaveStatement(statement, result, 1) != FALSE;
    }
    bool Commit() { return OpenRivalsNativeSaveCommit(connection, statement) != FALSE; }
    void Rollback() { assert(SQLEndTran(SQL_HANDLE_DBC, connection, SQL_ROLLBACK) == SQL_SUCCESS); }
    int Value()
    {
        assert(SQLExecDirect(statement, (SQLCHAR*)"SELECT value FROM #OpenRivalsSaveTest", SQL_NTS) == SQL_SUCCESS);
        assert(SQLFetch(statement) == SQL_SUCCESS);
        SQLINTEGER value = 0;
        SQLLEN indicator = 0;
        assert(SQLGetData(statement, 1, SQL_C_SLONG, &value, sizeof(value), &indicator) == SQL_SUCCESS);
        assert(OpenRivalsNativeSaveStatement(statement, SQL_SUCCESS, 0));
        assert(SQLEndTran(SQL_HANDLE_DBC, connection, SQL_ROLLBACK) == SQL_SUCCESS);
        return value;
    }
};

static void TestRealSQL()
{
    SQLHENV environment;
    SQLHDBC connection;
    SQLHSTMT statement;
    assert(SQLAllocHandle(SQL_HANDLE_ENV, SQL_NULL_HANDLE, &environment) == SQL_SUCCESS);
    assert(SQLSetEnvAttr(environment, SQL_ATTR_ODBC_VERSION, (SQLPOINTER)SQL_OV_ODBC3, 0) == SQL_SUCCESS);
    assert(SQLAllocHandle(SQL_HANDLE_DBC, environment, &connection) == SQL_SUCCESS);
    assert(SQLSetConnectAttr(connection, SQL_LOGIN_TIMEOUT, (SQLPOINTER)5, 0) == SQL_SUCCESS);
    SQLCHAR connect[] = "DRIVER={SQL Server};SERVER=127.0.0.1,14333;Trusted_Connection=Yes;DATABASE=master;";
    RETCODE result = SQLDriverConnect(connection, NULL, connect, SQL_NTS, NULL, 0, NULL, SQL_DRIVER_NOPROMPT);
    if (!SQL_SUCCEEDED(result))
    {
        SQLCHAR state[6], message[1024];
        SQLINTEGER code;
        SQLSMALLINT length;
        if (SQLGetDiagRec(SQL_HANDLE_DBC, connection, 1, state, &code, message, sizeof(message), &length) == SQL_SUCCESS)
            fprintf(stderr, "ODBC test connect failed [%s]: %s\n", state, message);
    }
    assert(SQL_SUCCEEDED(result));
    assert(SQLAllocHandle(SQL_HANDLE_STMT, connection, &statement) == SQL_SUCCESS);
    result = SQLExecDirect(statement, (SQLCHAR*)
        "CREATE TABLE #OpenRivalsSaveTest(value int NOT NULL CHECK(value >= 0));"
        "INSERT #OpenRivalsSaveTest VALUES(1);", SQL_NTS);
    assert(OpenRivalsNativeSaveStatement(statement, result, 1));
    assert(SQLSetConnectAttr(connection, SQL_ATTR_AUTOCOMMIT, (SQLPOINTER)SQL_AUTOCOMMIT_OFF, 0) == SQL_SUCCESS);
    SQLUINTEGER mode = SQL_AUTOCOMMIT_ON;
    assert(SQLGetConnectAttr(connection, SQL_ATTR_AUTOCOMMIT, &mode, sizeof(mode), NULL) == SQL_SUCCESS);
    assert(mode == SQL_AUTOCOMMIT_OFF);

    TestSQL db = {connection, statement};
    uint32_t completed = 0;
    db.queries.push_back("UPDATE #OpenRivalsSaveTest SET value = 2");
    db.queries.push_back("UPDATE #OpenRivalsSaveTest SET value = 3");
    assert(OpenRivalsNativeSaveTransaction(db, db.queries.size(), completed));
    assert(completed == 2 && db.Value() == 3);

    db.queries.clear();
    db.queries.push_back("UPDATE #OpenRivalsSaveTest SET value = 4");
    db.queries.push_back("UPDATE #OpenRivalsSaveTest SET value = 5; RAISERROR('injected native save failure',16,1)");
    assert(!OpenRivalsNativeSaveTransaction(db, db.queries.size(), completed));
    assert(completed == 1 && db.Value() == 3); // Earlier writes rolled back.

    db.queries.clear();
    db.queries.push_back("UPDATE #OpenRivalsSaveTest SET value = 6 WHERE value = 999");
    assert(!OpenRivalsNativeSaveTransaction(db, db.queries.size(), completed));
    assert(completed == 0 && db.Value() == 3); // Missing rows are not success.

    result = SQLExecDirect(statement, (SQLCHAR*)"UPDATE #OpenRivalsSaveTest SET value = 7", SQL_NTS);
    assert(!OpenRivalsNativeSaveStatement(statement, result, 2));
    db.Rollback();
    assert(db.Value() == 3); // Incomplete critical+account write pair.

    result = SQLExecDirect(statement, (SQLCHAR*)
        "UPDATE #OpenRivalsSaveTest SET value=9;"
        "SET XACT_ABORT ON;"
        "BEGIN TRY UPDATE #OpenRivalsSaveTest SET value=-1 END TRY "
        "BEGIN CATCH SELECT 1 END CATCH", SQL_NTS);
    // Even a procedure that hides its SQL error cannot commit a doomed batch.
    OpenRivalsNativeSaveStatement(statement, result, 0);
    assert(!OpenRivalsNativeSaveCommit(connection, statement));
    SQLFreeStmt(statement, SQL_CLOSE);
    db.Rollback();
    assert(db.Value() == 3);

    result = SQLExecDirect(statement, (SQLCHAR*)"BEGIN TRANSACTION", SQL_NTS);
    assert(OpenRivalsNativeSaveStatement(statement, result, 0));
    result = SQLExecDirect(statement, (SQLCHAR*)"UPDATE #OpenRivalsSaveTest SET value=10", SQL_NTS);
    assert(OpenRivalsNativeSaveStatement(statement, result, 1));
    assert(!OpenRivalsNativeSaveCommit(connection, statement)); // Unbalanced nesting.
    SQLFreeStmt(statement, SQL_CLOSE);
    db.Rollback();
    assert(db.Value() == 3);

    assert(SQLFreeHandle(SQL_HANDLE_STMT, statement) == SQL_SUCCESS);
    assert(SQLDisconnect(connection) == SQL_SUCCESS);
    assert(SQLFreeHandle(SQL_HANDLE_DBC, connection) == SQL_SUCCESS);
    assert(SQLFreeHandle(SQL_HANDLE_ENV, environment) == SQL_SUCCESS);
    puts("Native SQL commit/late-error/rollback/missing-row tests passed (session-local temp table only).");
}
#endif

int main()
{
    assert(OpenRivalsNativeSaveAllowed(true, true, "127.0.0.1"));
    assert(!OpenRivalsNativeSaveAllowed(false, true, "127.0.0.1"));
    assert(!OpenRivalsNativeSaveAllowed(true, false, "127.0.0.1"));
    assert(!OpenRivalsNativeSaveAllowed(true, true, "192.168.1.1"));
    assert(!OpenRivalsNativeSaveAllowed(true, true, "127.0.0.1.evil"));
    assert(!OpenRivalsNativeSaveAllowed(true, true, NULL));
    assert(OpenRivalsNativeSaveIdentity(true, 5, 5, 42, 42, 12, 12));
    assert(!OpenRivalsNativeSaveIdentity(false, 5, 5, 42, 42, 12, 12));
    assert(!OpenRivalsNativeSaveIdentity(true, 5, 6, 42, 42, 12, 12)); // Same pilot, reused socket.
    assert(!OpenRivalsNativeSaveIdentity(true, 5, 5, 42, 43, 12, 12));
    assert(!OpenRivalsNativeSaveIdentity(true, 5, 5, 42, 42, 12, 13));
    TestBarrier();
#ifdef OPENRIVALS_TEST_ODBC
    TestRealSQL();
#endif
    puts("Native save transaction/protocol tests passed.");
}
