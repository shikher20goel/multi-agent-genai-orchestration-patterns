/** Tests for the native Sequential Pipeline stages (research artifact). */
@IsTest
private class AopStageTest {
    @IsTest
    static void stagesChain() {
        insert new Account(Name = 'Aop Test Co', SLA__c = 'Gold');
        AopStageLookup.Request q1 = new AopStageLookup.Request();
        q1.accountName = 'aop test co';
        AopStageLookup.Result r1 = AopStageLookup.lookup(new List<AopStageLookup.Request>{ q1 })[0];
        System.assertEquals(true, r1.found);
        System.assertEquals('Gold', r1.tier);
        AopStageSla.Request q2 = new AopStageSla.Request();
        q2.accountName = 'Aop Test Co';
        q2.tier = r1.tier;
        q2.proof = r1.proof;
        AopStageSla.Result r2 = AopStageSla.responseTime(new List<AopStageSla.Request>{ q2 })[0];
        System.assertEquals(4, r2.responseHours);
        System.assertEquals(AopStageSla.code('s2|aop test co|Gold|4'), r2.finalProof);
    }

    @IsTest
    static void stageTwoRejectsAGuessedProof() {
        AopStageSla.Request q2 = new AopStageSla.Request();
        q2.accountName = 'Aop Test Co';
        q2.tier = 'Gold';
        q2.proof = 'deadbeef';
        AopStageSla.Result r2 = AopStageSla.responseTime(new List<AopStageSla.Request>{ q2 })[0];
        System.assertEquals(-1, r2.responseHours);
        System.assertEquals('INVALID', r2.finalProof);
    }

    @IsTest
    static void unknownAccount() {
        AopStageLookup.Request q1 = new AopStageLookup.Request();
        q1.accountName = 'No Such Account 0000';
        AopStageLookup.Result r1 = AopStageLookup.lookup(new List<AopStageLookup.Request>{ q1 })[0];
        System.assertEquals(false, r1.found);
        System.assertEquals('NONE', r1.proof);
    }
}
