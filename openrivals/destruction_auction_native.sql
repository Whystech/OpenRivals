SET NOCOUNT ON;
IF OBJECT_ID(N'dbo.OpenRivalsDestroyAuctionProcedureBackup',N'U') IS NULL
    CREATE TABLE dbo.OpenRivalsDestroyAuctionProcedureBackup (
        Name sysname NOT NULL PRIMARY KEY,
        Definition nvarchar(max) NOT NULL,
        SavedAt datetime2 NOT NULL DEFAULT SYSUTCDATETIME()
    );
INSERT dbo.OpenRivalsDestroyAuctionProcedureBackup(Name,Definition)
    SELECT p.name,m.definition FROM sys.procedures p
    JOIN sys.sql_modules m ON m.object_id=p.object_id
    WHERE p.name IN ('atum_DestroyAuction_AddItem','atum_DestroyAuction_GetItemList',
        'atum_DestroyAuction_InsertDestroyAuctionListup','atum_DestroyAuction_UpdateBiddingInfo',
        'atum_DestroyAuction_GetAuctionItem','atum_DestroyAuction_GetBiddingInfo',
        'atum_DestroyAuction_SetClearDestroyAuction')
        AND NOT EXISTS (SELECT 1 FROM dbo.OpenRivalsDestroyAuctionProcedureBackup b WHERE b.Name=p.name);
IF OBJECT_ID(N'dbo.OpenRivalsDestroyAuctionItem',N'U') IS NULL
BEGIN
    SELECT TOP(0) UniqueNumber+CONVERT(bigint,0) AS UniqueNumber,
        AccountUniqueNumber,Possess,ItemStorage,Wear,CurrentCount,ItemWindowIndex,
        ItemNum,NumOfEnchants,PrefixCodeNum,SuffixCodeNum,CurrentEndurance,ColorCode,
        UsingTimeStamp,CreatedTime,ShapeItemNum,MainSvrItemUID,CoolingTime
        INTO dbo.OpenRivalsDestroyAuctionItem FROM dbo.td_Store;
    ALTER TABLE dbo.OpenRivalsDestroyAuctionItem ALTER COLUMN UniqueNumber bigint NOT NULL;
    ALTER TABLE dbo.OpenRivalsDestroyAuctionItem ADD PRIMARY KEY(UniqueNumber);
END;
GO
CREATE OR ALTER PROCEDURE dbo.atum_DestroyAuction_AddItem
    @i_AccountUID int,@i_ItemUID bigint,@i_InitPrice int
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    BEGIN TRY
        BEGIN TRANSACTION;
        DECLARE @ench int=(SELECT COUNT(*) FROM dbo.td_Enchant WHERE TargetItemUniqueNumber=@i_ItemUID);
        IF EXISTS (SELECT 1 FROM dbo.td_Store WITH (UPDLOCK,HOLDLOCK)
            WHERE UniqueNumber=@i_ItemUID AND AccountUniqueNumber=@i_AccountUID AND ItemStorage=0)
        BEGIN
        IF EXISTS (SELECT 1 FROM dbo.td_Auction WHERE ItemUID=@i_ItemUID AND AuctionState IN (1,2,3,4))
            THROW 51000,'Destroyed item is already registered in an auction.',1;
        DELETE dbo.OpenRivalsDestroyAuctionItem WHERE UniqueNumber=@i_ItemUID;
        INSERT dbo.OpenRivalsDestroyAuctionItem
            SELECT s.* FROM dbo.td_Store s WITH (UPDLOCK,HOLDLOCK)
            JOIN dbo.td_Character c ON c.UniqueNumber=s.Possess AND c.AccountUniqueNumber=s.AccountUniqueNumber
            JOIN atum2_db_account.dbo.ti_ItemInfo i ON i.ItemNum=s.ItemNum
            CROSS JOIN dbo.OpenRivalsDestroyAuctionConfig cfg
            WHERE s.UniqueNumber=@i_ItemUID AND s.AccountUniqueNumber=@i_AccountUID
                AND s.ItemStorage=0 AND cfg.ID=1 AND cfg.Enabled=1 AND c.Level>=cfg.MinimumLevel
                AND ((i.Kind IN (0,1,2,3,4,5,6,7,8,9,10,16) AND @ench>=cfg.EquipmentEnchant)
                    OR (i.Kind IN (17,25,31) AND @ench>=cfg.SupportEnchant));
        INSERT dbo.td_Auction (ItemUID,ItemNum,ItemKind,ItemCount,PrefixCodeNum,SuffixCodeNum,
            EnchantCount,ShapeItemNum,ColorCode,MoneyType,Price,MyTenderPrice,DestroyedTime,
            AuctionState,AccountUID,CharacterUID,AuctionEndTime,LastBidTime)
            SELECT s.UniqueNumber,s.ItemNum,i.Kind,s.CurrentCount,s.PrefixCodeNum,s.SuffixCodeNum,
                @ench,s.ShapeItemNum,s.ColorCode,0,cfg.StartingPrice,0,GETDATE(),1,0,0,NULL,NULL
            FROM dbo.OpenRivalsDestroyAuctionItem s
            JOIN atum2_db_account.dbo.ti_ItemInfo i ON i.ItemNum=s.ItemNum
            CROSS JOIN dbo.OpenRivalsDestroyAuctionConfig cfg
            WHERE s.UniqueNumber=@i_ItemUID AND cfg.ID=1;
        END;
        DELETE dbo.td_Store WHERE UniqueNumber=@i_ItemUID AND AccountUniqueNumber=@i_AccountUID AND ItemStorage=0;
        IF NOT EXISTS (SELECT 1 FROM dbo.OpenRivalsDestroyAuctionItem WHERE UniqueNumber=@i_ItemUID)
            DELETE dbo.td_Enchant WHERE TargetItemUniqueNumber=@i_ItemUID
                AND NOT EXISTS (SELECT 1 FROM dbo.td_Store WHERE UniqueNumber=@i_ItemUID);
        COMMIT;
    END TRY
    BEGIN CATCH
        IF XACT_STATE()<>0 ROLLBACK;
        THROW;
    END CATCH;
END;
GO
CREATE OR ALTER PROCEDURE dbo.atum_DestroyAuction_GetItemList
    @i_starttime datetime,@i_endTime datetime,@i_auctionend datetime
AS
BEGIN
    SET NOCOUNT ON;
    UPDATE dbo.td_Auction SET AuctionState=4
        WHERE AuctionState IN (2,3) AND AuctionEndTime<=GETDATE();
    UPDATE dbo.td_Auction SET AuctionState=6
        WHERE AuctionState=1 AND DestroyedTime<@i_starttime;
    IF EXISTS (SELECT 1 FROM dbo.td_Auction WHERE AuctionState IN (2,3) AND AuctionEndTime>GETDATE())
        SELECT AuctionUID,ItemUID,ItemKind,ItemNum,ItemCount,PrefixCodeNum,SuffixCodeNum,
            EnchantCount,ShapeItemNum,ColorCode,DestroyedTime,MoneyType,Price,AuctionState,
            AccountUID,CharacterUID,AuctionEndTime
        FROM dbo.td_Auction WHERE AuctionState IN (2,3) AND AuctionEndTime>GETDATE();
    ELSE
    BEGIN
        UPDATE dbo.td_Auction SET AuctionEndTime=@i_auctionend,
            Price=(SELECT StartingPrice FROM dbo.OpenRivalsDestroyAuctionConfig WHERE ID=1)
            WHERE AuctionState=1 AND DestroyedTime>=@i_starttime AND DestroyedTime<=@i_endTime;
        SELECT AuctionUID,ItemUID,ItemKind,ItemNum,ItemCount,PrefixCodeNum,SuffixCodeNum,
            EnchantCount,ShapeItemNum,ColorCode,DestroyedTime,MoneyType,Price,AuctionState,
            AccountUID,CharacterUID,AuctionEndTime
        FROM dbo.td_Auction
        WHERE AuctionState=1 AND DestroyedTime>=@i_starttime AND DestroyedTime<=@i_endTime;
    END;
END;
GO
CREATE OR ALTER PROCEDURE dbo.atum_DestroyAuction_InsertDestroyAuctionListup
    @i_auctionUID bigint,@i_ItemUID bigint
AS
BEGIN
    SET NOCOUNT ON;
    UPDATE dbo.td_Auction SET AuctionState=2
        WHERE AuctionUID=@i_auctionUID AND ItemUID=@i_ItemUID AND AuctionState=1;
    INSERT dbo.OpenRivalsDestroyAuctionRound(AuctionUID,ClaimHours)
        SELECT a.AuctionUID,c.ClaimHours FROM dbo.td_Auction a
        CROSS JOIN dbo.OpenRivalsDestroyAuctionConfig c
        WHERE a.AuctionUID=@i_auctionUID AND a.ItemUID=@i_ItemUID AND a.AuctionState=2
            AND c.ID=1 AND NOT EXISTS (
                SELECT 1 FROM dbo.OpenRivalsDestroyAuctionRound WHERE AuctionUID=@i_auctionUID);
END;
GO
CREATE OR ALTER PROCEDURE dbo.atum_DestroyAuction_UpdateBiddingInfo
    @i_auctionUID bigint,@i_accountUID int,@i_charUID int,@i_Price int
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @previous TABLE(CharacterUID int,Price int,LastBidTime datetime,ItemUID bigint);
    UPDATE a WITH (UPDLOCK) SET CharacterUID=@i_charUID,AccountUID=@i_accountUID,
        Price=@i_Price,MyTenderPrice=@i_Price,LastBidTime=GETDATE(),AuctionState=3
        OUTPUT deleted.CharacterUID,deleted.Price,COALESCE(deleted.LastBidTime,deleted.DestroyedTime),deleted.ItemUID INTO @previous
        FROM dbo.td_Auction a
        JOIN dbo.td_Character c ON c.UniqueNumber=@i_charUID AND c.AccountUniqueNumber=@i_accountUID
        WHERE a.AuctionUID=@i_auctionUID AND a.AuctionState IN (2,3)
            AND a.AuctionEndTime>GETDATE() AND a.CharacterUID<>@i_charUID
            AND @i_Price>a.Price AND @i_Price<=2000000000
            AND @i_Price<=(SELECT COALESCE(SUM(CONVERT(bigint,CurrentCount)),0)
                FROM dbo.td_Store WHERE Possess=@i_charUID AND AccountUniqueNumber=@i_accountUID
                    AND ItemNum=7000022 AND ItemStorage=0);
    SELECT CharacterUID,Price,LastBidTime,ItemUID FROM @previous;
END;
GO
CREATE OR ALTER PROCEDURE dbo.atum_DestroyAuction_GetAuctionItem
    @i_auctionUID bigint,@i_ItemUID bigint,@i_price int,
    @i_buyerAUID int,@i_buyerCUID int,@i_possibletime int
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @result int=1002,@money bigint,@claim int;
    SELECT @claim=COALESCE((SELECT ClaimHours FROM dbo.OpenRivalsDestroyAuctionRound
        WHERE AuctionUID=@i_auctionUID),ClaimHours) FROM dbo.OpenRivalsDestroyAuctionConfig WHERE ID=1;
    BEGIN TRY
        BEGIN TRANSACTION;
        IF EXISTS (SELECT 1 FROM dbo.td_Auction a WITH (UPDLOCK,HOLDLOCK)
            JOIN dbo.td_Character c ON c.UniqueNumber=@i_buyerCUID AND c.AccountUniqueNumber=@i_buyerAUID
            JOIN dbo.OpenRivalsDestroyAuctionItem s ON s.UniqueNumber=a.ItemUID
            WHERE a.AuctionUID=@i_auctionUID AND a.ItemUID=@i_ItemUID AND a.Price=@i_price
                AND a.Price>0 AND a.CharacterUID=@i_buyerCUID AND a.AccountUID=@i_buyerAUID
                AND a.AuctionState IN (2,3,4) AND a.AuctionEndTime<=GETDATE()
                AND DATEADD(hour,@claim,a.AuctionEndTime)>GETDATE()
                AND NOT EXISTS (SELECT 1 FROM dbo.td_Store WHERE UniqueNumber=@i_ItemUID))
        BEGIN
            SELECT @money=MIN(UniqueNumber) FROM dbo.td_Store WITH (UPDLOCK,HOLDLOCK)
                WHERE Possess=@i_buyerCUID AND AccountUniqueNumber=@i_buyerAUID
                    AND ItemNum=7000022 AND ItemStorage=0 AND CurrentCount>=@i_price;
            IF @money IS NULL SET @result=1001;
            ELSE
            BEGIN
                SET IDENTITY_INSERT dbo.td_Store ON;
                INSERT dbo.td_Store (UniqueNumber,AccountUniqueNumber,Possess,ItemStorage,Wear,
                    CurrentCount,ItemWindowIndex,ItemNum,NumOfEnchants,PrefixCodeNum,SuffixCodeNum,
                    CurrentEndurance,ColorCode,UsingTimeStamp,CreatedTime,ShapeItemNum,MainSvrItemUID,CoolingTime)
                    SELECT UniqueNumber,@i_buyerAUID,@i_buyerCUID,0,0,
                        CurrentCount,99,ItemNum,NumOfEnchants,PrefixCodeNum,SuffixCodeNum,
                        CurrentEndurance,ColorCode,UsingTimeStamp,CreatedTime,ShapeItemNum,MainSvrItemUID,CoolingTime
                    FROM dbo.OpenRivalsDestroyAuctionItem WHERE UniqueNumber=@i_ItemUID;
                SET IDENTITY_INSERT dbo.td_Store OFF;
                UPDATE dbo.td_Store SET CurrentCount=CurrentCount-@i_price WHERE UniqueNumber=@money;
                UPDATE dbo.td_Auction SET AuctionState=5 WHERE AuctionUID=@i_auctionUID;
                SET @result=1000;
            END;
        END;
        COMMIT;
    END TRY
    BEGIN CATCH
        SET IDENTITY_INSERT dbo.td_Store OFF;
        IF XACT_STATE()<>0 ROLLBACK;
        THROW;
    END CATCH;
    SELECT @result,a.AuctionUID,a.ItemUID,a.ItemNum,a.ItemCount,a.PrefixCodeNum,a.SuffixCodeNum,
        a.EnchantCount,a.ShapeItemNum,a.ColorCode,a.MoneyType,a.Price,
        s.CurrentEndurance,s.CreatedTime,s.UsingTimeStamp,s.CoolingTime,s.MainSvrItemUID
    FROM dbo.td_Auction a LEFT JOIN dbo.OpenRivalsDestroyAuctionItem s ON s.UniqueNumber=a.ItemUID
    WHERE a.AuctionUID=@i_auctionUID;
END;
GO
CREATE OR ALTER PROCEDURE dbo.atum_DestroyAuction_GetBiddingInfo
    @i_CharUID int,@i_possibletime int
AS
BEGIN
    SET NOCOUNT ON;
    UPDATE dbo.td_Auction SET AuctionState=4
        WHERE AuctionState IN (2,3) AND AuctionEndTime<=GETDATE();
    -- The original client adds 24 hours to this field for its claim countdown.
    SELECT a.AuctionUID,a.ItemUID,a.ItemKind,a.ItemNum,a.ItemCount,a.PrefixCodeNum,a.SuffixCodeNum,
        a.EnchantCount,a.ShapeItemNum,a.ColorCode,a.DestroyedTime,a.MoneyType,a.Price,a.AuctionState,
        a.AccountUID,a.CharacterUID,
        DATEADD(hour,COALESCE(r.ClaimHours,@i_possibletime)-24,a.AuctionEndTime) AS AuctionEndTime,a.MyTenderPrice
    FROM dbo.td_Auction a LEFT JOIN dbo.OpenRivalsDestroyAuctionRound r ON r.AuctionUID=a.AuctionUID
    WHERE a.CharacterUID=@i_CharUID AND a.AuctionState IN (2,3,4)
        AND DATEADD(hour,COALESCE(r.ClaimHours,@i_possibletime),a.AuctionEndTime)>GETDATE();
END;
GO
CREATE OR ALTER PROCEDURE dbo.atum_DestroyAuction_SetClearDestroyAuction
    @i_starttime datetime,@i_endTime datetime,@i_possible int
AS
BEGIN
    SET NOCOUNT ON;
    UPDATE dbo.td_Auction SET AuctionState=4
        WHERE AuctionState IN (2,3) AND AuctionEndTime<=GETDATE();
END;
