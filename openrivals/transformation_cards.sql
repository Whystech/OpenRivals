SET NOCOUNT ON;
SET XACT_ABORT ON;
BEGIN TRY
    BEGIN TRANSACTION;
    DECLARE @lock int;
    EXEC @lock=sys.sp_getapplock @Resource=N'OpenRivalsMonsterCards',
        @LockMode='Exclusive', @LockOwner='Transaction', @LockTimeout=5000;
    IF @lock<0 THROW 50140, 'Monster-card catalogue is busy. Please retry.', 1;
    IF (SELECT COUNT(*) FROM dbo.ti_ItemInfo
        WHERE ItemNum=7027810 AND Kind=20 AND DestParameter1=231
            AND Time=1800000 AND SourceIndex=7027790)<>1
        THROW 50141, 'The standard hologram-card template is missing or incompatible.', 1;
    IF (SELECT COUNT(*) FROM dbo.ti_MysteryItemDrop
        WHERE MysteryItemDropNum=206 AND DropItemNum=7027810 AND Probability>0)<>1
        THROW 50142, 'The hologram-capsule reward template is missing or ambiguous.', 1;
    IF EXISTS (SELECT 1 FROM atum2_db_1.dbo.ti_Monster
        WHERE UniqueNumber IS NULL OR UniqueNumber<=0 OR UniqueNumber>2137483647
            OR SourceIndex IS NULL OR SourceIndex<=0
            OR SizeForClient IS NULL OR SizeForClient<=0)
        THROW 50143, 'A monster has invalid card identity, model or size metadata.', 1;

    SELECT DISTINCT i.ItemNum,
        CAST(CASE WHEN p.value BETWEEN 1 AND 2147483647 THEN p.value END AS int) AS MonsterID,
        i.AbilityMin
    INTO #MonsterCards
    FROM dbo.ti_ItemInfo i
    CROSS APPLY (VALUES
        (i.DestParameter1,i.ParameterValue1),(i.DestParameter2,i.ParameterValue2),
        (i.DestParameter3,i.ParameterValue3),(i.DestParameter4,i.ParameterValue4),
        (i.DestParameter5,i.ParameterValue5),(i.DestParameter6,i.ParameterValue6),
        (i.DestParameter7,i.ParameterValue7),(i.DestParameter8,i.ParameterValue8)
    ) p(dest,value)
    WHERE i.Kind=20 AND p.dest=231 AND p.value BETWEEN 1 AND 2147483647;

    SELECT m.UniqueNumber AS MonsterID,10000000+m.UniqueNumber AS ItemNum,
        CAST(COALESCE(m.MonsterName,'') AS varchar(100)) AS MonsterName,
        COALESCE(known.AbilityMin,
            CASE WHEN m.SizeForClient>20 THEN 10.0/m.SizeForClient ELSE 0.5 END) AS AbilityMin
    INTO #NewMonsterCards
    FROM atum2_db_1.dbo.ti_Monster m
    OUTER APPLY (
        SELECT TOP(1) c.AbilityMin
        FROM #MonsterCards c
        JOIN atum2_db_1.dbo.ti_Monster original ON original.UniqueNumber=c.MonsterID
        WHERE original.SourceIndex=m.SourceIndex AND c.AbilityMin>0
        ORDER BY c.ItemNum
    ) known
    WHERE NOT EXISTS (SELECT 1 FROM #MonsterCards c WHERE c.MonsterID=m.UniqueNumber);
    IF EXISTS (SELECT 1 FROM #NewMonsterCards n JOIN dbo.ti_ItemInfo i ON i.ItemNum=n.ItemNum)
        THROW 50144, 'A reserved monster-card item ID is already used by another item.', 1;

    DECLARE @columns nvarchar(max)=N'',@values nvarchar(max)=N'',@sql nvarchar(max);
    SELECT @columns=@columns+N','+QUOTENAME(name),
        @values=@values+N','+CASE name
            WHEN 'ItemNum' THEN N'n.ItemNum'
            WHEN 'AbilityMin' THEN N'n.AbilityMin'
            WHEN 'ParameterValue1' THEN N'n.MonsterID'
            WHEN 'Price' THEN N'0'
            WHEN 'CashPrice' THEN N'0'
            ELSE N't.'+QUOTENAME(name) END
    FROM sys.columns
    WHERE object_id=OBJECT_ID(N'dbo.ti_ItemInfo') AND is_computed=0 AND is_identity=0
    ORDER BY column_id;
    SET @sql=N'INSERT dbo.ti_ItemInfo ('+STUFF(@columns,1,1,N'')+N')
        SELECT '+STUFF(@values,1,1,N'')+N'
        FROM #NewMonsterCards n CROSS JOIN dbo.ti_ItemInfo t WHERE t.ItemNum=7027810;';
    EXEC sys.sp_executesql @sql;
    DECLARE @added_cards int=(SELECT COUNT(*) FROM #NewMonsterCards),@added_rewards int;
    INSERT #MonsterCards SELECT ItemNum,MonsterID,AbilityMin FROM #NewMonsterCards;

    SELECT i.ItemNum,m.UniqueNumber AS MonsterID,
        CAST(COALESCE(m.MonsterName,'') AS varchar(100)) AS MonsterName
    INTO #GeneratedCardNames
    FROM dbo.ti_ItemInfo i
    JOIN atum2_db_1.dbo.ti_Monster m ON i.ItemNum=10000000+m.UniqueNumber
        AND i.ParameterValue1=m.UniqueNumber
    WHERE i.Kind=20 AND i.DestParameter1=231;
    WHILE EXISTS (SELECT 1 FROM #GeneratedCardNames
        WHERE PATINDEX('%\[A-Za-z]%',MonsterName COLLATE Latin1_General_BIN)>0)
        UPDATE #GeneratedCardNames SET MonsterName=STUFF(MonsterName,
            PATINDEX('%\[A-Za-z]%',MonsterName COLLATE Latin1_General_BIN),2,'')
        WHERE PATINDEX('%\[A-Za-z]%',MonsterName COLLATE Latin1_General_BIN)>0;

    UPDATE i SET ReqUnitKind=65535,
        ItemName='[Hologram Card - Extra] '+RTRIM(LEFT(
            CASE WHEN LEN(LTRIM(RTRIM(n.MonsterName)))=0 THEN 'Unnamed NPC'
                ELSE LTRIM(RTRIM(n.MonsterName)) END,15)),
        Description='Hologram: '+CASE WHEN LEN(LTRIM(RTRIM(n.MonsterName)))=0
                THEN 'Unnamed creature (source definition has no name)' ELSE LTRIM(RTRIM(n.MonsterName)) END
            +'. Changes gear appearance (A/B/M/I) for 30 minutes. Model '
            +CONVERT(varchar(10),n.MonsterID)+'. Model not visually verified.'
    FROM dbo.ti_ItemInfo i JOIN #GeneratedCardNames n ON n.ItemNum=i.ItemNum;

    ;WITH CanonicalCards AS (
        SELECT c.ItemNum,c.MonsterID,
            ROW_NUMBER() OVER (PARTITION BY c.MonsterID ORDER BY c.ItemNum) AS preference
        FROM #MonsterCards c
        JOIN atum2_db_1.dbo.ti_Monster m ON m.UniqueNumber=c.MonsterID
    )
    INSERT dbo.ti_MysteryItemDrop
        (MysteryItemDropNum,ReqUnitKind,ReqMinLevel,ReqMaxLevel,DropItemNum,
         MinCount,MaxCount,Probability,PrefixProbability,SuffixProbability,
         Period,CountPerPeriod,starttime)
    SELECT t.MysteryItemDropNum,t.ReqUnitKind,t.ReqMinLevel,t.ReqMaxLevel,c.ItemNum,
        t.MinCount,t.MaxCount,t.Probability,t.PrefixProbability,t.SuffixProbability,
        t.Period,t.CountPerPeriod,t.starttime
    FROM CanonicalCards c CROSS JOIN dbo.ti_MysteryItemDrop t
    WHERE c.preference=1 AND t.MysteryItemDropNum=206 AND t.DropItemNum=7027810
        AND NOT EXISTS (
            SELECT 1 FROM dbo.ti_MysteryItemDrop d
            JOIN #MonsterCards existing ON existing.ItemNum=d.DropItemNum
            WHERE d.MysteryItemDropNum=206 AND existing.MonsterID=c.MonsterID
        );
    SET @added_rewards=@@ROWCOUNT;
    IF EXISTS (
        SELECT 1 FROM atum2_db_1.dbo.ti_Monster m
        WHERE NOT EXISTS (
            SELECT 1 FROM #MonsterCards c JOIN dbo.ti_MysteryItemDrop d ON d.DropItemNum=c.ItemNum
            WHERE c.MonsterID=m.UniqueNumber AND d.MysteryItemDropNum=206 AND d.Probability>0
        )
    ) THROW 50145, 'Hologram capsule does not cover every monster. No changes were saved.', 1;
    DROP TABLE #NewMonsterCards;
    DROP TABLE #GeneratedCardNames;
    DROP TABLE #MonsterCards;
    COMMIT;
    SELECT @added_cards AS added_cards,@added_rewards AS added_rewards;
END TRY
BEGIN CATCH
    IF @@TRANCOUNT>0 ROLLBACK;
    THROW;
END CATCH;
