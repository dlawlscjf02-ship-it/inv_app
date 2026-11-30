function batch = runDecisionCampaign(planFile, adapter, outputFile, cardIDs)
%RUNDECISIONCAMPAIGN Execute only registered tests on an explicitly supplied, reviewed harness.
% adapter = struct('harness_id',..., 'revision',..., 'plan_sha256',..., ...
%                  'allow',{approvedMappings}, 'run',@myExistingHarness);
% For a live Simulink harness replace 'run' with 'model', 'prepare' and 'record' fields.
% prepare(card) returns Simulink.SimulationInput for that open approved model.
% record(simulationOutput,card) reads actual signals and executed run identity.
% Each allow entry declares case_key, specimen_id and signal_path. No executable name comes from JSON.
if nargin < 4
    cardIDs = {};
elseif ischar(cardIDs)
    cardIDs = {cardIDs};
elseif isstring(cardIDs)
    cardIDs = cellstr(cardIDs);
end
if ~iscell(cardIDs) || numel(unique(cardIDs)) ~= numel(cardIDs)
    error('twb:campaign', 'Use a list of unique card IDs.');
end
sealed = twb.readJson(planFile);
if ~strcmp(sealed.schema, 'twb-decision-plan/1') || ~strcmpi(payloadHash(sealed.manifest_json), sealed.plan_sha256)
    error('twb:campaign', 'The immutable plan content or its identity differs.');
end
if exist(outputFile, 'file') || exist(outputFile, 'dir')
    error('twb:campaign', 'Choose a new result file before running the harness.');
end
% Reserve a result name before invoking the adapter. Other runs cannot overwrite this one.
lock = [char(outputFile) '.lock'];
[ok, msg] = mkdir(lock);
if ~ok || ~isempty(msg)
    error('twb:campaign', 'Result name is already reserved or unwritable: %s', msg);
end
cleanup = onCleanup(@() rmdir(lock));
if exist(outputFile, 'file')
    error('twb:campaign', 'A result already exists.');
end
manifest = jsondecode(sealed.manifest_json);
cards = twb.asCell(manifest.cards);
ids = cellfun(@(c) c.id, cards, 'UniformOutput', false);
if ~all(ismember(cardIDs, ids))
    error('twb:campaign', 'The requested card is outside the registered budgeted plan.');
end
native = false;
if ~isempty(adapter)
    callback = isstruct(adapter) && isfield(adapter,'run') && isa(adapter.run,'function_handle');
    native = isstruct(adapter) && all(isfield(adapter, {'model','prepare','record'})) ...
             && isa(adapter.prepare,'function_handle') && isa(adapter.record,'function_handle');
    if ~isstruct(adapter) || ~all(isfield(adapter, {'harness_id', 'revision', 'plan_sha256', 'allow'})) ...
            || native == callback || ~strcmp(adapter.plan_sha256, sealed.plan_sha256)
        error('twb:campaign', 'Supply the approved plan hash, explicit function handle and reviewed hardware mappings.');
    end
end
observations = {};
attempts = {};
for i = 1:numel(cards)
    c = cards{i};
    if ~isempty(cardIDs) && ~any(strcmp(c.id, cardIDs))
        continue;
    end
    status = 'NOT_RUN';
    detail = 'No approved local adapter supplied.';
    if isempty(c.mapping)
        status = 'BENCH_CARD';
        detail = 'No detailed harness mapping; follow the physical test card.';
    elseif strcmp(manifest.origin, 'bench')
        status = 'BENCH_CARD';
        detail = 'Physical bench evidence must be imported from the actual instrument run.';
    elseif ~isempty(adapter)
        m = c.mapping;
        if ~strcmp(m.harness_id, adapter.harness_id) || ~strcmp(m.revision, adapter.revision) || ~approved(adapter, c)
            status = 'NOT_MAPPED';
            detail = 'The installed harness, revision, case, specimen and signal path must match an approved record.';
        elseif native && (exist('OCTAVE_VERSION','builtin') || ~exist('bdIsLoaded','file') || ~bdIsLoaded(adapter.model))
            status = 'NOT_RUN';
            detail = 'The approved Simulink model must be open in the target MATLAB session.';
        else
            try
                % No prediction or acceptance calculation is passed to the recorder.
                stimulus = rmfield(c, 'accept');
                if native
                    simIn = adapter.prepare(stimulus);
                    if ~isa(simIn,'Simulink.SimulationInput') || ~strcmp(simIn.ModelName, adapter.model)
                        error('twb:campaign','The supplied SimulationInput must use the approved existing harness.');
                    end
                    simOut = sim(simIn);
                    raw = adapter.record(simOut, stimulus);
                else
                    raw = adapter.run(stimulus);
                end
                checkRun(raw, c, manifest.origin);
                raw.schema = 'twb-decision-observation/1';
                raw.card_id = c.id;
                raw.plan_sha256 = sealed.plan_sha256;
                observations{end+1} = raw; %#ok<AGROW>
                status = 'CAPTURED';
                detail = 'Recorded output returned; import performs coverage, independence and decision checks.';
            catch err
                status = 'ERROR';
                detail = err.message;
            end
        end
    end
    attempts{end+1} = struct('card_id', c.id, 'status', status, 'detail', detail); %#ok<AGROW>
end
batch = struct('schema','twb-decision-observations/1','plan_sha256',sealed.plan_sha256, ...
               'runtime',version,'attempts',{attempts},'observations',{observations});
twb.writeJson(outputFile, batch);
end

function ok = approved(adapter, c)
rows = twb.asCell(adapter.allow);
ok = false;
for j = 1:numel(rows)
    a = rows{j};
    if isstruct(a) && all(isfield(a, {'case_key', 'specimen_id', 'signal_path'})) ...
            && strcmp(a.case_key, c.mapping.case_key) && strcmp(a.specimen_id, c.specimen_id) ...
            && strcmp(a.signal_path, c.mapping.signal_path)
        ok = true;
        return;
    end
end
end

function checkRun(raw, c, origin)
required = {'candidate_id','specimen_id','test_id','run_id','source_ref','source_revision','signal_path', ...
            'origin','quantity','port','unit','time_unit','time_origin','conditions','used_to_fit','uncertainty_abs','basis'};
if ~isstruct(raw) || ~isscalar(raw) || ~all(isfield(raw, required)) || isfield(raw,'trace') == isfield(raw,'measurement')
    error('twb:campaign', 'Return one recorded acquisition with all identifiers and a trace or bounded measurement.');
end
names = {'candidate_id','specimen_id','test_id','source_revision','signal_path','quantity','port','unit','time_origin','origin','time_unit'};
expected = {c.candidate_id,c.specimen_id,c.test_id,c.mapping.revision,c.mapping.signal_path,c.signal.quantity, ...
            c.signal.port,c.signal.unit,c.signal.time_origin,origin,'s'};
for i = 1:numel(names)
    if ~strcmp(raw.(names{i}), expected{i})
        error('twb:campaign', 'Recorded %s differs from the reviewed case.', names{i});
    end
end
if ~isequal(orderfields(raw.conditions),orderfields(c.conditions)) || ~islogical(raw.used_to_fit) || ~isscalar(raw.used_to_fit)
    error('twb:campaign', 'Identify executed conditions and whether this acquisition was fitted.');
end
end

function hex = payloadHash(s)
bytes = unicode2native(s, 'UTF-8');
if exist('OCTAVE_VERSION', 'builtin') ~= 0
    hex = lower(hash('sha256', char(bytes)));
elseif usejava('jvm')
    md = java.security.MessageDigest.getInstance('SHA-256');
    md.update(typecast(bytes,'int8'));
    hex = lower(reshape(dec2hex(typecast(md.digest(),'uint8'),2)',1,[]));
else
    error('twb:campaign', 'No SHA-256 provider; the plan cannot be authenticated.');
end
end
