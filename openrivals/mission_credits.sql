SET XACT_ABORT ON;
BEGIN TRANSACTION;
IF OBJECT_ID('dbo.OpenRivalsMissionCreditConfig','U') IS NULL
BEGIN
    CREATE TABLE dbo.OpenRivalsMissionCreditConfig (
        ID int NOT NULL PRIMARY KEY CHECK (ID=1),
        Enabled bit NOT NULL DEFAULT 0,
        Percentage int NOT NULL DEFAULT 100 CHECK (Percentage BETWEEN 0 AND 1000)
    );
END;
INSERT dbo.OpenRivalsMissionCreditConfig(ID)
    SELECT 1 WHERE NOT EXISTS (
        SELECT 1 FROM dbo.OpenRivalsMissionCreditConfig WITH (UPDLOCK,HOLDLOCK) WHERE ID=1
    );
IF OBJECT_ID('dbo.OpenRivalsMissionCreditWallet','U') IS NULL
    CREATE TABLE dbo.OpenRivalsMissionCreditWallet (
        AccountUniqueNumber int NOT NULL PRIMARY KEY,
        PendingCredits bigint NOT NULL CHECK (PendingCredits>=0)
    );
IF OBJECT_ID('dbo.OpenRivalsMissionCreditAward','U') IS NULL
    CREATE TABLE dbo.OpenRivalsMissionCreditAward (
        AwardID bigint IDENTITY NOT NULL PRIMARY KEY,
        CharacterUniqueNumber int NOT NULL,
        QuestIndex int NOT NULL,
        RewardSPI bigint NOT NULL,
        Percentage int NOT NULL,
        Credits bigint NOT NULL,
        CreatedAt datetime2 NOT NULL DEFAULT SYSUTCDATETIME()
    );
COMMIT;
GO
CREATE OR ALTER PROCEDURE dbo.OpenRivals_CompleteRewardQuest
    @character int, @quest int, @state tinyint, @progress bigint,
    @spi bigint, @start bigint, @delete bit
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    IF @spi<0 OR @spi>2000000000 OR @state<>2
        THROW 50100, 'Invalid native mission reward.', 1;
    BEGIN TRY
        BEGIN TRANSACTION;
        DECLARE @credits bigint=0, @percentage int=0, @account int, @balance int,
            @pending bigint, @deposit int;
        IF EXISTS (
            SELECT 1 FROM dbo.td_CharacterQuest WITH (UPDLOCK,HOLDLOCK)
            WHERE CharacterUniqueNumber=@character AND QuestIndex=@quest
                AND QuestState=1 AND QuestPlayTimeStamp=@start
        )
        BEGIN
            SELECT @percentage=CASE WHEN Enabled=1 THEN Percentage ELSE 0 END
            FROM dbo.OpenRivalsMissionCreditConfig WHERE ID=1;
            SET @credits=(@spi*@percentage)/100;
            SELECT @account=AccountUniqueNumber FROM dbo.td_Character
            WHERE UniqueNumber=@character AND (Race & 16384)=0;
            IF @credits>0 OR EXISTS (
                SELECT 1 FROM dbo.OpenRivalsMissionCreditWallet
                WHERE AccountUniqueNumber=@account AND PendingCredits>0
            )
            BEGIN
                IF @account IS NULL THROW 50101, 'Mission character no longer exists.', 1;
                SELECT @balance=CashPoint FROM atum2_db_account.dbo.td_Account WITH (UPDLOCK,HOLDLOCK)
                WHERE AccountUniqueNumber=@account;
                IF @balance IS NULL OR @balance<0
                    THROW 50102, 'Account has an unsupported credit balance.', 1;
                SELECT @pending=PendingCredits FROM dbo.OpenRivalsMissionCreditWallet WITH (UPDLOCK,HOLDLOCK)
                WHERE AccountUniqueNumber=@account;
                IF @pending IS NULL
                BEGIN
                    SET @pending=0;
                    INSERT INTO dbo.OpenRivalsMissionCreditWallet VALUES (@account,0);
                END;
                SET @pending=@pending+@credits;
                SET @deposit=CONVERT(int,CASE WHEN @balance>=2000000000 THEN 0
                    WHEN @pending>2000000000-@balance THEN 2000000000-@balance ELSE @pending END);
                UPDATE atum2_db_account.dbo.td_Account SET CashPoint=CashPoint+@deposit
                WHERE AccountUniqueNumber=@account;
                UPDATE dbo.OpenRivalsMissionCreditWallet SET PendingCredits=@pending-@deposit
                WHERE AccountUniqueNumber=@account;
            END;
            IF @credits>0
                INSERT INTO dbo.OpenRivalsMissionCreditAward
                    (CharacterUniqueNumber,QuestIndex,RewardSPI,Percentage,Credits)
                VALUES (@character,@quest,@spi,@percentage,@credits);
            IF @delete=1
                EXEC dbo.atum_DeleteQuest @character,@quest;
            ELSE
                EXEC dbo.atum_UpdateQuestState @character,@quest,@state,@progress;
        END;
        COMMIT;
        SELECT @credits AS credits;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT>0 ROLLBACK;
        THROW;
    END CATCH;
END;
GO
CREATE OR ALTER PROCEDURE dbo.OpenRivals_UpdateRewardQuest
    @character int, @quest int, @state tinyint, @progress bigint, @spi bigint, @start bigint
AS
BEGIN
    SET NOCOUNT ON;
    EXEC dbo.OpenRivals_CompleteRewardQuest @character,@quest,@state,@progress,@spi,@start,0;
END;
GO
CREATE OR ALTER PROCEDURE dbo.OpenRivals_DeleteRewardQuest
    @character int, @quest int, @spi bigint, @start bigint
AS
BEGIN
    SET NOCOUNT ON;
    EXEC dbo.OpenRivals_CompleteRewardQuest @character,@quest,2,0,@spi,@start,1;
END;
