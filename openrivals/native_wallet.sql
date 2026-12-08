CREATE OR ALTER PROCEDURE dbo.Billing_Get_Point @i_AccName varchar(20)
AS
BEGIN
    SET NOCOUNT ON;
    SELECT 0 AS result,CashPoint AS credits,0 AS bonus
    FROM atum2_db_account.dbo.td_Account WHERE AccountName=@i_AccName;
END;
GO
CREATE OR ALTER PROCEDURE dbo.Billing_Buy_Item
    @i_AccName varchar(20), @i_CharName varchar(20), @i_ItemNum varchar(50),
    @i_ItemName varchar(40), @i_InsertCount tinyint, @i_ItemCashPrice int, @i_AccIP varchar(20)
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    IF @i_ItemCashPrice IS NULL OR @i_ItemCashPrice<0 OR @i_InsertCount IS NULL OR @i_InsertCount<1
        THROW 50103, 'Invalid native cash-shop payment.', 1;
    BEGIN TRY
        BEGIN TRANSACTION;
        DECLARE @account int,@character int,@before int,@after int;
        SELECT @account=AccountUniqueNumber,@before=CashPoint
        FROM atum2_db_account.dbo.td_Account WITH (UPDLOCK,HOLDLOCK)
        WHERE AccountName=@i_AccName;
        SELECT @character=UniqueNumber FROM dbo.td_Character
        WHERE AccountUniqueNumber=@account AND CharacterName=@i_CharName AND (Race & 16384)=0;
        IF @character IS NULL OR @before IS NULL
        BEGIN
            COMMIT;
            SELECT 1 AS result,0 AS credits,0 AS bonus;
            RETURN;
        END;
        IF @before<@i_ItemCashPrice
        BEGIN
            COMMIT;
            SELECT 2 AS result,@before AS credits,0 AS bonus;
            RETURN;
        END;
        SET @after=@before-@i_ItemCashPrice;
        UPDATE atum2_db_account.dbo.td_Account SET CashPoint=@after WHERE AccountUniqueNumber=@account;
        INSERT INTO atum2_db_account.dbo.atum_Log_Billing
            (AccountUID,AccountName,CharUID,CharName,ItemNum,ItemName,InsertCount,
             ItemCashPrice,CashPoint,RemainingCashPoint,AccountIP)
        VALUES (@account,@i_AccName,@character,@i_CharName,@i_ItemNum,@i_ItemName,
            @i_InsertCount,@i_ItemCashPrice,@before,@after,@i_AccIP);
        COMMIT;
        -- FieldServer delivers the item; the web-shop helper would deliver it twice.
        SELECT 0 AS result,@after AS credits,0 AS bonus;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT>0 ROLLBACK;
        THROW;
    END CATCH;
END;
