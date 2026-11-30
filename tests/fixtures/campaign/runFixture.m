function runFixture(folder)
plan = fullfile(folder,'plan.json');
adapter = syntheticEnergyAdapter(plan);
twb.runDecisionCampaign(plan,adapter,fullfile(folder,'captured.json'));
adapter.allow = {};
twb.runDecisionCampaign(plan,adapter,fullfile(folder,'unmapped.json'));
adapter = rmfield(syntheticEnergyAdapter(plan),'run');
adapter.model = 'Demo_Target_Not_Installed';
adapter.prepare = @(c) c;
adapter.record = @(out,c) out;
twb.runDecisionCampaign(plan,adapter,fullfile(folder,'simulink-not-run.json'));
end
