/**
 * Native Sequential Pipeline, stage 1 (research artifact; reads Account, writes nothing).
 * Returns the account's service tier and a proof code that stage 2 requires.
 */
public without sharing class AopStageLookup {
    public class Request {
        @InvocableVariable(label='Account name' description='Exact name of the account to look up' required=true)
        public String accountName;
    }
    public class Result {
        @InvocableVariable(label='Service tier' description='The service tier of the account, for example Gold')
        public String tier;
        @InvocableVariable(label='Stage 1 proof code' description='Code that must be passed unchanged to the second stage')
        public String proof;
        @InvocableVariable(label='Found' description='Whether an account with that name exists')
        public Boolean found;
    }

    @InvocableMethod(label='AOP Look Up Account Tier' description='Stage 1 of the SLA pipeline: looks up an account by its exact name and returns its service tier and a proof code for stage 2.')
    public static List<Result> lookup(List<Request> requests) {
        List<Result> out = new List<Result>();
        for (Request r : requests) {
            Result res = new Result();
            String name = r.accountName == null ? '' : r.accountName.trim();
            List<Account> rows = [SELECT Id, Name, SLA__c FROM Account WHERE Name = :name LIMIT 1];
            res.found = !rows.isEmpty() && rows[0].SLA__c != null;
            if (res.found) {
                res.tier = rows[0].SLA__c;
                res.proof = AopStageSla.code('s1|' + rows[0].Name.toLowerCase() + '|' + rows[0].SLA__c);
            } else {
                res.tier = 'UNKNOWN';
                res.proof = 'NONE';
            }
            out.add(res);
        }
        return out;
    }
}
