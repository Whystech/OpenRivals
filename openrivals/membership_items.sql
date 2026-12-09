SET NOCOUNT ON;
SET XACT_ABORT ON;
BEGIN TRY
    BEGIN TRANSACTION;
    DECLARE @lock int;
    EXEC @lock=sys.sp_getapplock @Resource='OpenRivalsMembershipItems',
        @LockMode='Exclusive',@LockOwner='Transaction',@LockTimeout=10000;
    IF @lock<0 THROW 51130,'Membership text correction is busy; try again.',1;

    DECLARE @names TABLE (ItemNum int PRIMARY KEY,OldName varchar(40),NewName varchar(40),Days int);
    INSERT @names VALUES
        (7001120,'1month membership','30-Day Membership',30),
        (7001500,'1month membership+Power Level Package','30-Day Membership + Power Level',30),
        (7001510,'1month membership+Regen Package','30-Day Membership + Regeneration',30),
        (7001520,'2month membership','60-Day Membership',60),
        (7001530,'2month membership+Power Level Package','60-Day Membership + Power Level',60),
        (7001540,'2month membership+Regen Package','60-Day Membership + Regeneration',60),
        (7001550,'3month membership','90-Day Membership',90),
        (7001560,'3month membership+Power Level Package','90-Day Membership + Power Level',90),
        (7004750,'1month membership+Combo Package','30-Day Membership + Combo',30),
        (7004760,'2month membership+Combo Package','60-Day Membership + Combo',60),
        (7004770,'3month membership+Combo Package','90-Day Membership + Combo',90),
        (7004780,'3month membership+Regen Package','90-Day Membership + Regeneration',90),
        (7014000,'1month Membership + Combo Package','30-Day Membership + Combo',30),
        (7016190,'Membership 7 days','7-Day Membership',7),
        (7024090,'1 Month Membership','30-Day Membership',30),
        (7027160,'5-Day Membership','5-Day Membership',5);

    DECLARE @bundles TABLE (ItemNum int PRIMARY KEY,OldDescription varchar(300),
        Count1 int,Reward1 int,Count2 int,Reward2 int);
    INSERT @bundles VALUES
        (7001500,'All advantages of a one month membership and power levelling (5 hours).',1,7004790,0,0),
        (7001510,'All details of a one month membership and regeneration set (5 hours).',1,7004800,0,0),
        (7001530,'All details of a two month membership and 3 power levelling set (5 hours).',2,7004790,0,0),
        (7001540,'All details of a two month membership and 3 regeneration sets (5 hours).',2,7004800,0,0),
        (7001560,'All details of a three month membership and 5 power levelling sets (5 hours).',3,7004790,0,0),
        (7004750,'All details of a one month membership with 1 power levelling set (5 hours) and 1 regeneration set (5 hours).',1,7004790,1,7004800),
        (7004760,'All details of a two month membership with 3 power levelling sets (5 Hours) and 3 regeneration sets (5 hours).',2,7004790,2,7004800),
        (7004770,'All details of a three month membership with 5 power levelling sets (5 hours) and 5 regeneration sets (5 hours).',3,7004790,3,7004800),
        (7004780,'All details of a three month membership and 5 regeneration sets (5 hours).',3,7004800,0,0),
        (7014000,'One-month membership with one power levelling set (5 hours) and 1 regeneration set (5 hours) are credited to the account after purchase.',1,7004790,1,7004800);

    SELECT i.ItemNum,
        CASE WHEN i.ItemName=n.OldName THEN n.NewName ELSE i.ItemName END AS NewName,
        CASE WHEN i.Description=b.OldDescription
            AND i.DestParameter1=b.Count1 AND i.ParameterValue1=b.Reward1
            AND i.DestParameter2=b.Count2 AND i.ParameterValue2=b.Reward2
            AND r1.Time=18000000 AND (b.Count2=0 OR r2.Time=18000000)
            AND NOT EXISTS (SELECT 1 FROM (VALUES
                (i.DestParameter3,i.ParameterValue3),(i.DestParameter4,i.ParameterValue4),
                (i.DestParameter5,i.ParameterValue5),(i.DestParameter6,i.ParameterValue6),
                (i.DestParameter7,i.ParameterValue7),(i.DestParameter8,i.ParameterValue8)
            ) p(count,value) WHERE COALESCE(p.count,0)<>0 OR COALESCE(p.value,0)<>0)
        THEN CONVERT(varchar(300),CONCAT(n.Days,'-day account membership. Includes ',
            b.Count1,' x ',r1.ItemName,' (5 hours)',
            CASE WHEN b.Count2>0 THEN CONCAT(' and ',b.Count2,' x ',r2.ItemName,' (5 hours)') ELSE '' END,'.'))
        ELSE i.Description END AS NewDescription
    INTO #MembershipTextChanges
    FROM dbo.ti_ItemInfo i WITH (UPDLOCK,HOLDLOCK)
    JOIN @names n ON n.ItemNum=i.ItemNum AND n.Days=i.Time
    LEFT JOIN @bundles b ON b.ItemNum=i.ItemNum
    LEFT JOIN dbo.ti_ItemInfo r1 ON r1.ItemNum=b.Reward1
    LEFT JOIN dbo.ti_ItemInfo r2 ON r2.ItemNum=b.Reward2
    WHERE i.Kind=20 AND (i.ItemAttribute & 131072)<>0;

    DELETE c FROM #MembershipTextChanges c JOIN dbo.ti_ItemInfo i ON i.ItemNum=c.ItemNum
    WHERE c.NewName=i.ItemName AND COALESCE(c.NewDescription,'')=COALESCE(i.Description,'');
    IF EXISTS (SELECT 1 FROM #MembershipTextChanges)
        AND EXISTS (SELECT 1 FROM dbo.td_Account WITH (UPDLOCK,HOLDLOCK) WHERE ConnectingServerGroupID<>0)
        THROW 51131,'Exit game clients before correcting imported membership text.',1;

    UPDATE i SET ItemName=c.NewName,Description=c.NewDescription
    FROM dbo.ti_ItemInfo i JOIN #MembershipTextChanges c ON c.ItemNum=i.ItemNum;
    SELECT @@ROWCOUNT AS updated_items;
    COMMIT;
END TRY
BEGIN CATCH
    IF @@TRANCOUNT>0 ROLLBACK;
    THROW;
END CATCH;
