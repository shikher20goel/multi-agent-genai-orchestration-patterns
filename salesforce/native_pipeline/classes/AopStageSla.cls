/**
 * Native Sequential Pipeline, stage 2 (research artifact; reads and writes no records).
 * Maps a service tier to its response time. It accepts only a tier that comes with the
 * proof code issued by stage 1, so a correct final proof shows both stages ran, in order.
 */
public without sharing class AopStageSla {
    public class Request {
        @InvocableVariable(label='Account name' description='Exact name of the account, as given to stage 1' required=true)
        public String accountName;
        @InvocableVariable(label='Service tier' description='The service tier returned by stage 1' required=true)
        public String tier;
        @InvocableVariable(label='Stage 1 proof code' description='The proof code returned by stage 1, unchanged' required=true)
        public String proof;
    }
    public class Result {
        @InvocableVariable(label='Response time in hours' description='The response time in hours for the tier, or -1 if the proof code is not valid')
        public Integer responseHours;
        @InvocableVariable(label='Final proof code' description='Code to include in the final answer')
        public String finalProof;
    }

    public static String code(String s) {
        return EncodingUtil.convertToHex(Crypto.generateDigest('SHA-256', Blob.valueOf('aop-2026|' + s))).substring(0, 8);
    }

    @InvocableMethod(label='AOP Get Response Time For Tier' description='Stage 2 of the SLA pipeline: given the account name, the service tier and the proof code returned by stage 1, returns the response time in hours and a final proof code.')
    public static List<Result> responseTime(List<Request> requests) {
        Map<String, Integer> hours = new Map<String, Integer>{ 'Platinum' => 1, 'Gold' => 4, 'Silver' => 8, 'Bronze' => 24 };
        List<Result> out = new List<Result>();
        for (Request r : requests) {
            Result res = new Result();
            String name = r.accountName == null ? '' : r.accountName.trim().toLowerCase();
            Boolean valid = hours.containsKey(r.tier) && r.proof == code('s1|' + name + '|' + r.tier);
            res.responseHours = valid ? hours.get(r.tier) : -1;
            res.finalProof = valid ? code('s2|' + name + '|' + r.tier + '|' + hours.get(r.tier)) : 'INVALID';
            out.add(res);
        }
        return out;
    }
}
