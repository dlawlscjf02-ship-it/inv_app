function adapter = syntheticEnergyAdapter(planFile)
% Synthetic, independent existing numerical harness for the registered capacitor example.
% This fixture has a separately fixed allow-list. Never install it as a company or physical-bench adapter.
approved = '22c1895e41de4a60f2302afcb2992b6cad84ad254ed5343aaf8ef167d13b1c46';
plan = twb.readJson(planFile);
if ~strcmp(plan.plan_sha256,approved)
    error('Demo fixture only supports its reviewed, unmodified energy campaign.');
end
allow = {};
for specimen = {'DEMO-WB-C500-A','DEMO-WB-C1000-A'}
    for key = {'NORMAL','MILD','REGEN','HOLD'}
        allow{end+1} = struct('case_key',key{1},'specimen_id',specimen{1}, ...
                              'signal_path','Demo/TestBus/Cap_V'); %#ok<AGROW>
    end
end
adapter = struct('harness_id','DEMO-ENERGY','revision','MODEL-A','plan_sha256',approved, ...
                 'allow',{allow},'run',@acquire);
end

function raw = acquire(c)
keys = {'NORMAL','MILD','REGEN','HOLD'};
energy = [0,8,40,35];
i = find(strcmp(keys,c.mapping.case_key),1);
if isempty(i)
    error('Unknown installed pulse.');
end
cond = struct('initial_voltage_V',600.,'delivered_energy_J',energy(i),'pulse_duration_s',.01);
% A separate integrator solves dV/dt=P/(C*V) with constant applied power, without using Python's Vpeak formula.
t = linspace(0,cond.pulse_duration_s,101);
values = zeros(size(t));
values(1) = cond.initial_voltage_V;
P = cond.delivered_energy_J/cond.pulse_duration_s;
if strcmp(c.specimen_id,'DEMO-WB-C500-A')
    C = 500e-6; article = 'C500';
elseif strcmp(c.specimen_id,'DEMO-WB-C1000-A')
    C = 1000e-6; article = 'C1000';
else
    error('Unknown installed article.');
end
for j = 2:numel(t)
    dt = t(j)-t(j-1);
    mid = values(j-1) + .5*dt*P/(C*values(j-1));
    values(j) = values(j-1) + dt*P/(C*mid);
end
raw = struct('test_id', c.mapping.case_key,'candidate_id', article,'specimen_id',c.specimen_id, ...
    'origin','synthetic_replay','run_id',['oct-' c.id],'source_ref','independent midpoint integrator', ...
    'source_revision','MODEL-A','signal_path','Demo/TestBus/Cap_V','time_unit','s', ...
    'time_origin','start_of_acquisition','unit','V','quantity','dc_link_voltage','port','capacitor_dc_terminal', ...
    'conditions',cond,'used_to_fit',false,'uncertainty_abs',.05,'time_error_s',0, ...
    'basis','Synthetic fixed-step integration at an ideal capacitor terminal.', ...
    'trace',struct('time_s',t,'values',values));
end
