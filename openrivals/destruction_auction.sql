SET NOCOUNT ON;
IF OBJECT_ID(N'dbo.OpenRivalsDestroyAuctionConfig',N'U') IS NULL
BEGIN
    CREATE TABLE dbo.OpenRivalsDestroyAuctionConfig (
        ID int NOT NULL PRIMARY KEY CHECK(ID=1),
        Enabled bit NOT NULL DEFAULT 1,
        IntervalHours int NOT NULL DEFAULT 3 CHECK(IntervalHours IN (1,2,3,4,6,8,12,24)),
        DurationMinutes int NOT NULL DEFAULT 180 CHECK(DurationMinutes BETWEEN 1 AND 1440),
        MinimumLevel int NOT NULL DEFAULT 100 CHECK(MinimumLevel BETWEEN 1 AND 255),
        EquipmentEnchant int NOT NULL DEFAULT 13 CHECK(EquipmentEnchant BETWEEN 0 AND 40),
        SupportEnchant int NOT NULL DEFAULT 3 CHECK(SupportEnchant BETWEEN 0 AND 40),
        SelectionPercent int NOT NULL DEFAULT 50 CHECK(SelectionPercent BETWEEN 0 AND 100),
        StartingPrice int NOT NULL DEFAULT 100000 CHECK(StartingPrice BETWEEN 1 AND 2000000000),
        RequireChip bit NOT NULL DEFAULT 1,
        ClaimHours int NOT NULL DEFAULT 24,
        StartOnBoot bit NOT NULL DEFAULT 1,
        CHECK(DurationMinutes<=IntervalHours*60)
    );
END;
INSERT dbo.OpenRivalsDestroyAuctionConfig(ID)
    SELECT 1 WHERE NOT EXISTS (
        SELECT 1 FROM dbo.OpenRivalsDestroyAuctionConfig WITH (UPDLOCK,HOLDLOCK) WHERE ID=1
    );
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints WHERE name='CK_OpenRivalsDestroyAuction_ClaimHours')
    ALTER TABLE dbo.OpenRivalsDestroyAuctionConfig WITH CHECK
        ADD CONSTRAINT CK_OpenRivalsDestroyAuction_ClaimHours CHECK(ClaimHours BETWEEN 1 AND 24);
IF OBJECT_ID(N'dbo.OpenRivalsDestroyAuctionPolicyHistory',N'U') IS NULL
    CREATE TABLE dbo.OpenRivalsDestroyAuctionPolicyHistory (
        ID bigint IDENTITY PRIMARY KEY,
        SavedAt datetime2 NOT NULL DEFAULT SYSUTCDATETIME(),
        Policy nvarchar(max) NOT NULL
    );
IF OBJECT_ID(N'dbo.OpenRivalsDestroyAuctionRound',N'U') IS NULL
    CREATE TABLE dbo.OpenRivalsDestroyAuctionRound (
        AuctionUID bigint NOT NULL PRIMARY KEY,
        ClaimHours int NOT NULL
    );
