SET NOCOUNT ON;
SET XACT_ABORT ON;
BEGIN TRY
    BEGIN TRANSACTION;
    DECLARE @character int,@account int,@connection int,@kind tinyint,
        @old_count int,@wear tinyint,@using int,@lock int;
    EXEC @lock=sys.sp_getapplock @Resource=@profile,
        @LockMode='Exclusive',@LockOwner='Transaction',@LockTimeout=5000;
    IF @lock<0 THROW 50150, 'This inventory is busy. Please retry.', 1;
    SELECT @character=c.UniqueNumber,@account=p.AccountUniqueNumber,@connection=a.ConnectingServerGroupID
    FROM dbo.OpenRivalsPilot p
    JOIN dbo.td_Character c WITH (UPDLOCK,HOLDLOCK)
        ON c.UniqueNumber=p.CharacterUniqueNumber AND c.AccountUniqueNumber=p.AccountUniqueNumber
    JOIN atum2_db_account.dbo.td_Account a WITH (UPDLOCK,HOLDLOCK)
        ON a.AccountUniqueNumber=p.AccountUniqueNumber
    WHERE p.ProfileID=@profile AND (c.Race & 16384)=0;
    IF @character IS NULL THROW 50151, 'The linked game pilot is missing.', 1;
    IF @connection IS NULL OR @connection<>0
        THROW 50152, 'This pilot is still online. Exit the game normally first.', 1;
    IF EXISTS (SELECT 1 FROM dbo.td_Market WHERE AccountUniqueNumber=@account)
        OR EXISTS (SELECT 1 FROM dbo.td_Auction WHERE AccountUID=@account)
        THROW 50153, 'Resolve market and auction records before editing inventory.', 1;
    IF @operation<>'add'
    BEGIN
        SELECT @item=ItemNum,@old_count=CurrentCount,@wear=Wear,@using=UsingTimeStamp
        FROM dbo.td_Store WITH (UPDLOCK,HOLDLOCK)
        WHERE UniqueNumber=@uid AND AccountUniqueNumber=@account
            AND Possess=@character AND ItemStorage=0;
        IF @item IS NULL THROW 50154, 'This cargo stack no longer belongs to the selected pilot.', 1;
        IF @wear<>0 OR @using<>0
            THROW 50155, 'Unequip or deactivate this item in game before editing it.', 1;
        IF @old_count<>@expected
            THROW 50156, 'This stack changed. Refresh inventory and try again.', 1;
    END;
    SELECT @kind=i.Kind FROM atum2_db_account.dbo.ti_ItemInfo i
    WHERE i.ItemNum=@item AND {item_filter};
    IF @kind IS NULL
        THROW 50157, 'This item is not editable. Use the pilot wallet for SPI, or the native game for skills and pets.', 1;
    IF @operation='quantity' AND dbo.atum_IsCountableItem(@kind)<>1
        THROW 50158, 'Only stackable item quantities can be changed.', 1;
    IF @operation='add'
    BEGIN
        IF dbo.atum_IsCountableItem(@kind)<>1 AND @quantity<>1
            THROW 50159, 'Equipment is added one piece at a time, not as a stack.', 1;
        IF (SELECT COUNT(*) FROM dbo.td_Store WITH (UPDLOCK,HOLDLOCK)
            WHERE AccountUniqueNumber=@account AND Possess=@character AND ItemStorage=0)>=61
            THROW 50160, 'The editor base-inventory limit is reached. Remove cargo or edit an existing stack.', 1;
        INSERT dbo.td_Store
            (AccountUniqueNumber,Possess,ItemStorage,Wear,CurrentCount,ItemWindowIndex,
             ItemNum,NumOfEnchants,PrefixCodeNum,SuffixCodeNum,CurrentEndurance,ColorCode,
             UsingTimeStamp,CreatedTime,ShapeItemNum,MainSvrItemUID,CoolingTime)
        SELECT @account,@character,0,0,
            CASE WHEN dbo.atum_IsCountableItem(Kind)=1 THEN @quantity
                WHEN dbo.atum_IsChargableItem(Kind)=1 THEN Charging ELSE 1 END,
            99,ItemNum,0,0,0,Endurance,0,0,GETDATE(),0,0,0
        FROM atum2_db_account.dbo.ti_ItemInfo WHERE ItemNum=@item;
    END
    ELSE IF @operation='quantity'
        UPDATE dbo.td_Store SET CurrentCount=@quantity WHERE UniqueNumber=@uid;
    ELSE IF @operation='remove'
    BEGIN
        {cleanup}
        DELETE FROM dbo.td_Store WHERE UniqueNumber=@uid;
    END;
    COMMIT;
END TRY
BEGIN CATCH
    IF @@TRANCOUNT>0 ROLLBACK;
    THROW;
END CATCH;
