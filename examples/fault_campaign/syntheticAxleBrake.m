function adapter = syntheticAxleBrake(planFile)
% Numerical fixture for voltage-and-shaft.json. Uses a fixed sample interval and a separate reviewed allow list.
plan = twb.readJson(planFile);
approved = '4d8198e5cc0f5b20b36ca57e2eb8be3dff54b01736339e4e2df770d055e79c02';
assert(strcmp(plan.plan_sha256, approved), 'Synthetic fixture requires its reviewed plan.');
allow = {};
for specimen = {'SYN-Axle-A','SYN-Axle-B'}
    for trial = {'NORMAL','OPEN','HOLD'}
        for signal = {'V','T'}
            if strcmp(signal{1},'V')
                path = 'Demo/CapU';
            else
                path = 'Demo/ReducerTorque';
            end
            allow{end+1} = struct('case_key',[signal{1} '-' trial{1}], ...
                'specimen_id',specimen{1},'signal_path',path); %#ok<AGROW>
        end
    end
end
adapter = struct('harness_id','SYN-LOAD-RELEASE','revision','SYN-R1','plan_sha256',approved, ...
                 'allow',{allow},'run',@sample);
end

function result = sample(card)
% Constant-speed dynamometer, first-order braking current, negative shaft torque.
% With the battery isolated, recovered mechanical power charges the HV capacitor.
key = card.mapping.case_key;
voltage = key(1) == 'V';
opened = ~strcmp(key(3:end),'NORMAL');
rpm = 600 + 100*strcmp(key(3:end),'HOLD');
if strcmp(card.specimen_id,'SYN-Axle-A')
    id = 'A'; C = 500e-6; rated = 32;
else
    assert(strcmp(card.specimen_id,'SYN-Axle-B'));
    id = 'B'; C = 1000e-6; rated = 16;
end
conditions = struct('battery_isolated',opened,'duration_s',.01,'initial_dc_V',600.,'shaft_speed_rpm',rpm);
t = linspace(0,.01,501); dt = t(2)-t(1); tau = .002;
target = double(opened) * rated * rpm / 600;
amps = zeros(size(t)); joules = zeros(size(t));
for k = 2:numel(t)
    mid = amps(k-1) + .5*dt*(target-amps(k-1))/tau;
    amps(k) = amps(k-1) + dt*(target-mid)/tau;
    joules(k) = joules(k-1) + dt*.90*2.5*mid*rpm*pi/30;
end
if voltage
    values = sqrt(600^2 + 2*joules/C);
    quantity = 'dc_link_voltage'; port = 'capacitor_dc_terminal'; unit = 'V'; path = 'Demo/CapU';
else
    values = -2.5*amps;
    quantity = 'output_shaft_torque'; port = 'reducer_output_shaft'; unit = 'N·m'; path = 'Demo/ReducerTorque';
end
if opened
    origin = 'observed_contactor_opening';
    % The fixed-step event log records every transition, including the state at the end.
    ref = struct('quantity','main_contactor_open','unit','1','signal_path','Demo/ContactorPosition', ...
        'basis','Synthetic discrete position observer records each transition.','time_s',[-1e-9,0,.01000001], ...
        'active',logical([0,1,1]),'complete_transitions',true);
    t = [-1e-9,t,.01000001]; values = [values(1),values,values(end)];
else
    origin = 'start_of_normal_hold';
end
result = struct('test_id',key,'candidate_id',id,'specimen_id',card.specimen_id, ...
    'run_id',['synthetic-' card.id],'origin','synthetic_replay','source_ref',['fixed-step axle recorder/' id '/' key], ...
    'source_revision','SYN-R1','signal_path',path,'time_unit','s','time_origin',origin,'used_to_fit',false, ...
    'unit',unit,'quantity',quantity,'port',port,'conditions',conditions,'time_error_s',double(opened)*1e-9, ...
    'clock_error_model','common_offset','uncertainty_abs',.1,'basis','Synthetic 20 us midpoint time series.', ...
    'trace',struct('time_s',t,'values',values));
if opened
    result.reference_event = ref;
end
end
