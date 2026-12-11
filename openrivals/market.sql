SET NOCOUNT ON;
SET XACT_ABORT ON;
IF OBJECT_ID(N'dbo.OpenRivalsMarketConfig', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.OpenRivalsMarketConfig (
        ID int NOT NULL PRIMARY KEY CHECK(ID=1),
        Enabled bit NOT NULL DEFAULT 0,
        MerchantCharacter int NULL,
        StockPerNation int NOT NULL DEFAULT 160 CHECK(StockPerNation BETWEEN 1 AND 1000),
        CashSPIRate int NOT NULL DEFAULT 1000 CHECK(CashSPIRate BETWEEN 1 AND 100000),
        LastRefresh datetime NULL
    );
END;
INSERT dbo.OpenRivalsMarketConfig(ID)
    SELECT 1 WHERE NOT EXISTS (
        SELECT 1 FROM dbo.OpenRivalsMarketConfig WITH (UPDLOCK,HOLDLOCK) WHERE ID=1
    );
IF OBJECT_ID(N'dbo.OpenRivalsMarketStock', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.OpenRivalsMarketStock (
        MarketUID bigint NOT NULL PRIMARY KEY,
        CreatedAt datetime NOT NULL,
        ExpiresAt datetime NOT NULL,
        Tier tinyint NOT NULL CHECK(Tier BETWEEN 0 AND 2),
        CHECK(ExpiresAt>CreatedAt AND ExpiresAt<=DATEADD(hour,24,CreatedAt))
    );
END;
GO
CREATE OR ALTER VIEW dbo.OpenRivalsMarketCatalog AS
SELECT i.ItemNum, i.ItemName, i.Kind, i.ReqMinLevel, i.ReqUnitKind,
    i.Price, i.CashPrice, i.Scarcity, i.Endurance, i.Charging, i.MinTradeQuantity,
    CASE i.Kind
        WHEN 0 THEN 7 WHEN 1 THEN 3 WHEN 2 THEN 8 WHEN 3 THEN 4
        WHEN 4 THEN 6 WHEN 5 THEN 5 WHEN 7 THEN 9 WHEN 9 THEN 11 WHEN 10 THEN 12
        WHEN 16 THEN CASE WHEN (i.ReqUnitKind & 1)<>0 THEN 14
            WHEN (i.ReqUnitKind & 16)<>0 THEN 15 WHEN (i.ReqUnitKind & 256)<>0 THEN 16
            WHEN (i.ReqUnitKind & 4096)<>0 THEN 17 END
        WHEN 17 THEN CASE WHEN (i.ReqUnitKind & 1)<>0 THEN 29
            WHEN (i.ReqUnitKind & 16)<>0 THEN 30 WHEN (i.ReqUnitKind & 256)<>0 THEN 31
            WHEN (i.ReqUnitKind & 4096)<>0 THEN 32 END
        WHEN 18 THEN 34 WHEN 19 THEN 40 WHEN 20 THEN 37 WHEN 21 THEN 36
        WHEN 25 THEN CASE WHEN (i.ReqUnitKind & 1)<>0 THEN 19
            WHEN (i.ReqUnitKind & 16)<>0 THEN 20 WHEN (i.ReqUnitKind & 256)<>0 THEN 21
            WHEN (i.ReqUnitKind & 4096)<>0 THEN 22 END
        WHEN 26 THEN 26 WHEN 27 THEN 35 WHEN 28 THEN 36 WHEN 31 THEN 24
        WHEN 32 THEN 25 WHEN 35 THEN 38 WHEN 36 THEN 27
    END AS MarketKind,
    CASE WHEN i.Kind IN (18,19,20,21,27,28) THEN 1 ELSE 0 END AS Countable
FROM atum2_db_account.dbo.ti_ItemInfo i
WHERE i.ItemNum>0 AND LEN(LTRIM(RTRIM(i.ItemName)))>0
    AND i.Kind IN (0,1,2,3,4,5,7,9,10,16,17,18,19,20,21,25,26,27,28,31,32,35,36)
    -- Cash is allowed; bound, quest, kill-mark, arena and unsavable items are not.
    AND (i.ItemAttribute & 33556886)=0
    AND (i.ReqRace & 3968)=0
    AND i.ReqMinLevel BETWEEN 1 AND 160
    AND i.Endurance>=0
    AND (i.Price>0 OR i.CashPrice>0)
    AND UPPER(i.ItemName) NOT LIKE '%[[]GM[]]%'
    AND UPPER(i.ItemName) NOT LIKE 'GM %'
    AND UPPER(i.ItemName) NOT LIKE '%ADMIN%'
    AND UPPER(i.ItemName) NOT LIKE '%QUEST%'
    AND UPPER(i.ItemName) NOT LIKE '%TEST%'
    AND UPPER(i.ItemName) NOT LIKE '%DUMMY%';
GO
CREATE OR ALTER PROCEDURE dbo.OpenRivals_MarketTick
    @NativeLifetimeMinutes int=10080
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    IF @NativeLifetimeMinutes<1 THROW 50100, 'Invalid native market lifetime.', 1;
    BEGIN TRY
        BEGIN TRANSACTION;
        DECLARE @lock int;
        EXEC @lock=sys.sp_getapplock @Resource=N'OpenRivalsMarketTick',
            @LockMode='Exclusive', @LockOwner='Transaction', @LockTimeout=5000;
        IF @lock<0 THROW 50101, 'Market rotation is busy.', 1;
        DECLARE @now datetime=GETDATE(), @enabled bit, @merchant int, @target int, @rate int, @account int;
        SELECT @enabled=Enabled,@merchant=MerchantCharacter,@target=StockPerNation,@rate=CashSPIRate
        FROM dbo.OpenRivalsMarketConfig WITH (UPDLOCK,HOLDLOCK) WHERE ID=1;
        SELECT @account=AccountUniqueNumber FROM dbo.td_Character WHERE UniqueNumber=@merchant;
        UPDATE m SET MarketState=3 FROM dbo.td_Market m
        JOIN dbo.OpenRivalsMarketStock s ON s.MarketUID=m.MarketUID
        WHERE m.MarketState=1 AND (s.ExpiresAt<=@now OR @enabled=0);
        DELETE st FROM dbo.td_Store st JOIN dbo.td_Market m ON m.ItemUID=st.UniqueNumber
        JOIN dbo.OpenRivalsMarketStock s ON s.MarketUID=m.MarketUID
        WHERE m.MarketState<>1 AND st.Possess=@merchant AND st.AccountUniqueNumber=@account;
        IF @enabled=1
        BEGIN
            IF @account IS NULL THROW 50102, 'Hidden market merchant is missing.', 1;
            DECLARE @nation tinyint=2, @missing int;
            WHILE @nation<=4
            BEGIN
                SELECT @missing=@target-COUNT(*) FROM dbo.td_Market m
                JOIN dbo.OpenRivalsMarketStock s ON s.MarketUID=m.MarketUID
                WHERE m.MarketState=1 AND m.MarketItemInfl=@nation;
                DECLARE @item int,@name varchar(100),@kind tinyint,@level tinyint,@gear int,
                    @price bigint,@cash int,@scarcity int,@endurance float,@count int,@tier tinyint,
                    @expires datetime,@uid bigint,@market bigint,@minutes int;
                DECLARE stock CURSOR LOCAL FAST_FORWARD FOR
                    SELECT TOP (CASE WHEN @missing>0 THEN @missing ELSE 0 END)
                        c.ItemNum,c.ItemName,c.MarketKind,c.ReqMinLevel,c.ReqUnitKind,
                        p.UnitPrice*q.Quantity,c.CashPrice,c.Scarcity,c.Endurance,q.Quantity
                    FROM dbo.OpenRivalsMarketCatalog c
                    CROSS APPLY (SELECT CASE WHEN CONVERT(bigint,c.CashPrice)*@rate>c.Price
                        THEN CONVERT(bigint,c.CashPrice)*@rate ELSE CONVERT(bigint,c.Price) END UnitPrice) p
                    CROSS APPLY (SELECT CASE WHEN c.Countable=1 THEN
                        CASE WHEN c.MinTradeQuantity>1 THEN c.MinTradeQuantity ELSE 1 END
                        WHEN c.Kind IN (0,1,2,3,4,5,7,9,10,31,32)
                        THEN CASE WHEN c.Charging>0 THEN c.Charging ELSE 0 END ELSE 1 END Quantity) q
                    WHERE c.MarketKind IS NOT NULL AND p.UnitPrice>0
                        AND q.Quantity>0
                        AND p.UnitPrice*CASE WHEN c.Countable=1 THEN q.Quantity ELSE 1 END<=2000000000
                        AND NOT EXISTS (SELECT 1 FROM dbo.td_Market m
                            JOIN dbo.OpenRivalsMarketStock s ON s.MarketUID=m.MarketUID
                            WHERE m.MarketState=1 AND m.MarketItemInfl=@nation AND m.ItemNum=c.ItemNum)
                    ORDER BY ROW_NUMBER() OVER (PARTITION BY c.MarketKind,c.ReqMinLevel/10,
                        CASE WHEN c.CashPrice>0 THEN 1 ELSE 0 END ORDER BY NEWID()),NEWID();
                OPEN stock;
                FETCH NEXT FROM stock INTO @item,@name,@kind,@level,@gear,@price,@cash,@scarcity,@endurance,@count;
                WHILE @@FETCH_STATUS=0
                BEGIN
                    -- Ammunition/charging is not a stack quantity for equipment pricing.
                    IF @kind<33 SELECT @price=CASE WHEN CONVERT(bigint,CashPrice)*@rate>Price
                        THEN CONVERT(bigint,CashPrice)*@rate ELSE Price END
                        FROM dbo.OpenRivalsMarketCatalog WHERE ItemNum=@item;
                    SET @tier=CASE WHEN @cash>0 OR @scarcity>=3 OR @level>=90 THEN 2
                        WHEN @scarcity>=1 OR @level>=50 THEN 1 ELSE 0 END;
                    SET @minutes=CASE @tier WHEN 2 THEN 720+CONVERT(int,RAND(CHECKSUM(NEWID()))*721)
                        WHEN 1 THEN 240+CONVERT(int,RAND(CHECKSUM(NEWID()))*481)
                        ELSE 60+CONVERT(int,RAND(CHECKSUM(NEWID()))*181) END;
                    SET @expires=DATEADD(minute,@minutes,@now);
                    INSERT dbo.td_Store (AccountUniqueNumber,Possess,ItemStorage,Wear,CurrentCount,
                        ItemWindowIndex,ItemNum,NumOfEnchants,PrefixCodeNum,SuffixCodeNum,
                        CurrentEndurance,ColorCode,UsingTimeStamp,CreatedTime,ShapeItemNum,MainSvrItemUID,CoolingTime)
                    VALUES (@account,@merchant,0,0,@count,99,@item,0,0,0,@endurance,0,0,@now,0,0,0);
                    SET @uid=CONVERT(bigint,SCOPE_IDENTITY());
                    INSERT dbo.td_Market (ItemUID,AccountUniqueNumber,CharacterUniqueNumber,MarketKind,
                        Name,ItemNum,Count,PrefixCodeNum,SuffixCodeNum,EnchantCount,ShapeItemNum,ColorCode,
                        ReqMinLevel,ReqUnitKind,RegistrationTime,MoneyType,Price,MarketState,MarketItemInfl)
                    VALUES (@uid,@account,@merchant,@kind,@name,@item,@count,0,0,0,0,0,@level,@gear,
                        DATEADD(minute,-@NativeLifetimeMinutes,@expires),0,CONVERT(int,@price),1,@nation);
                    SET @market=CONVERT(bigint,SCOPE_IDENTITY());
                    INSERT dbo.OpenRivalsMarketStock VALUES (@market,@now,@expires,@tier);
                    FETCH NEXT FROM stock INTO @item,@name,@kind,@level,@gear,@price,@cash,@scarcity,@endurance,@count;
                END;
                CLOSE stock;
                DEALLOCATE stock;
                SET @nation=@nation+2;
            END;
        END;
        UPDATE dbo.OpenRivalsMarketConfig SET LastRefresh=@now WHERE ID=1;
        COMMIT;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT>0 ROLLBACK;
        THROW;
    END CATCH;
    SELECT m.* FROM dbo.td_Market m JOIN dbo.OpenRivalsMarketStock s ON s.MarketUID=m.MarketUID
    WHERE m.MarketState=1 OR s.ExpiresAt>DATEADD(day,-2,@now);
END;
GO
CREATE OR ALTER PROCEDURE dbo.OpenRivals_MarketBuy
    @MarketUID bigint,@ItemUID bigint,@ItemNum int,@ItemCount int,
    @BuyerAccount int,@BuyerCharacter int,@Merge tinyint,
    @MergeItemUID bigint=0,@MoneyItemUID bigint=0
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.OpenRivalsMarketStock WHERE MarketUID=@MarketUID)
    BEGIN
        EXEC dbo.atum_Market_BuyTradeItem @MarketUID,@ItemUID,@ItemNum,@ItemCount,
            @BuyerAccount,@BuyerCharacter,@Merge;
        RETURN;
    END;
    DECLARE @result tinyint=2,@price int,@seller int,@account int,@state tinyint,@expiry datetime,
        @stack bigint,@change bigint=0,@money bigint,@balance int,@nation tinyint;
    BEGIN TRY
        BEGIN TRANSACTION;
        SELECT @state=m.MarketState,@price=m.Price,@seller=m.CharacterUniqueNumber,
            @account=m.AccountUniqueNumber,@expiry=s.ExpiresAt,@nation=m.MarketItemInfl
        FROM dbo.td_Market m WITH (UPDLOCK,HOLDLOCK)
        JOIN dbo.OpenRivalsMarketStock s ON s.MarketUID=m.MarketUID
        WHERE m.MarketUID=@MarketUID AND m.ItemUID=@ItemUID AND m.ItemNum=@ItemNum AND m.Count=@ItemCount
            AND m.MoneyType=0;
        IF @state=1 AND @expiry<=GETDATE()
        BEGIN
            UPDATE dbo.td_Market SET MarketState=3 WHERE MarketUID=@MarketUID;
            SET @result=3;
        END
        ELSE IF @state=1
        BEGIN
            IF @price<=0 OR @ItemCount<=0 THROW 50103, 'Invalid generated stock.', 1;
            IF NOT EXISTS (SELECT 1 FROM dbo.td_Character WHERE UniqueNumber=@BuyerCharacter
                AND AccountUniqueNumber=@BuyerAccount AND InfluenceType=@nation AND UniqueNumber<>@seller)
                THROW 50104, 'Invalid market buyer or faction.', 1;
            SELECT TOP(1) @money=UniqueNumber,@balance=CurrentCount FROM dbo.td_Store WITH (UPDLOCK,HOLDLOCK)
                WHERE Possess=@BuyerCharacter AND AccountUniqueNumber=@BuyerAccount
                    AND ItemNum=7000022 AND ItemStorage=0
                    AND (@MoneyItemUID=0 OR UniqueNumber=@MoneyItemUID)
                ORDER BY UniqueNumber;
            IF @money IS NULL OR @balance<@price THROW 50105, 'Not enough SPI.', 1;
            IF NOT EXISTS (SELECT 1 FROM dbo.td_Store WITH (UPDLOCK,HOLDLOCK)
                WHERE UniqueNumber=@ItemUID AND Possess=@seller AND AccountUniqueNumber=@account
                    AND ItemNum=@ItemNum AND CurrentCount=@ItemCount AND Wear=0 AND ItemStorage=0)
                THROW 50106, 'Generated physical item is missing.', 1;
            IF @Merge=1
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM dbo.OpenRivalsMarketCatalog WHERE ItemNum=@ItemNum AND Countable=1)
                    THROW 50107, 'This item cannot be stacked.', 1;
                SELECT TOP(1) @stack=UniqueNumber FROM dbo.td_Store WITH (UPDLOCK,HOLDLOCK)
                    WHERE Possess=@BuyerCharacter AND AccountUniqueNumber=@BuyerAccount
                        AND ItemNum=@ItemNum AND ItemStorage=0
                        AND (@MergeItemUID=0 OR UniqueNumber=@MergeItemUID)
                    ORDER BY UniqueNumber;
                IF @stack IS NULL THROW 50108, 'Target item stack is missing.', 1;
                UPDATE dbo.td_Store SET CurrentCount=CurrentCount+@ItemCount
                    WHERE UniqueNumber=@stack AND CONVERT(bigint,CurrentCount)+@ItemCount<=2000000000;
                IF @@ROWCOUNT<>1 THROW 50109, 'Target item stack is full.', 1;
                DELETE dbo.td_Store WHERE UniqueNumber=@ItemUID;
                SET @change=@ItemCount;
            END
            ELSE
                UPDATE dbo.td_Store SET Possess=@BuyerCharacter,AccountUniqueNumber=@BuyerAccount
                    WHERE UniqueNumber=@ItemUID;
            UPDATE dbo.td_Store SET CurrentCount=CurrentCount-@price WHERE UniqueNumber=@money;
            UPDATE dbo.td_Market SET MarketState=2 WHERE MarketUID=@MarketUID;
            SET @result=1;
        END;
        COMMIT;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT>0 ROLLBACK;
        THROW;
    END CATCH;
    -- Exactly the native four-column result; level 255 marks SQL-paid server stock.
    SELECT @result AS re_val,@change AS nChangeCount,CONVERT(int,0) AS sellerCharUID,
        CONVERT(tinyint,255) AS sellerLevel;
END;
