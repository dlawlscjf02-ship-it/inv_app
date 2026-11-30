function inventory = exportFaultInventory(architectureModel, faultModels, outputFile, revision)
%EXPORTFAULTINVENTORY Read the open System Composer architecture and named fault owners.
%   twb.exportFaultInventory('PE_Arch', {'InverterPlant'}, 'PE.inventory.json', 'design-r17')
%   Include each behaviour model of interest. A model not open, dirty, or unreadable
%   is recorded as NOT_READ. The function does not select faults or run simulations.
arch = char(architectureModel);
outputFile = char(outputFile);
revision = char(revision);
if isempty(strtrim(arch)) || isempty(strtrim(revision))
    error('twb:inventory', 'Specify the architecture model and its controlled design revision.');
end
[~, ~, ext] = fileparts(outputFile);
if ~strcmpi(ext, '.json')
    error('twb:inventory', 'Choose a JSON output file.');
end
schema = 'twb-company-fault-inventory/1';
if isfile(outputFile)
    prior = twb.readJson(outputFile);
    if ~isstruct(prior) || ~isfield(prior, 'schema') || ~strcmp(prior.schema, schema) || ...
            ~isfield(prior, 'architecture_model') || ~strcmp(prior.architecture_model, arch)
        error('twb:inventory', 'The destination contains another document. Choose a new file.');
    end
end
owners = unique([{arch}; reshape(cellstr(string(faultModels)), [], 1)], 'stable');
if any(cellfun(@(s) isempty(strtrim(s)), owners))
    error('twb:inventory', 'A fault owner must have an explicit model name.');
end
inventory = struct('schema', schema, 'origin', 'MATLAB_INVENTORY', 'architecture_model', arch, 'revision', revision, ...
    'release', version('-release'), 'tables', struct(), 'models', {{}}, 'issues', {{}});
try
    savedModel(arch);
    [exported, problems] = systemcomposer.exportModel(arch);
    for key = reshape(fieldnames(exported), 1, [])
        name = key{1};
        if istable(exported.(name))
            rows = table2struct(exported.(name));
            inventory.tables.(name) = reshape(num2cell(rows), 1, []);
        end
    end
    for problem = reshape(string(problems), 1, [])
        if strlength(strtrim(problem)) > 0
            inventory.issues{end+1} = char(problem);
        end
    end
catch err
    inventory.issues{end+1} = sprintf('%s: %s', arch, err.message);
end
for k = 1:numel(owners)
    owner = owners{k};
    entry = struct('name', owner, 'file_sha256', '', 'status', 'NOT_READ', 'faults', {{}}, 'detail', '');
    try
        file = savedModel(owner);
        entry.file_sha256 = twb.sha256File(file);
        if isempty(entry.file_sha256)
            error('twb:inventory', 'Could not hash the saved model.');
        end
        faults = Simulink.fault.findFaults(owner);
        rows = cell(1, numel(faults));
        for j = 1:numel(faults)
            f = faults(j);
            trigger = char(f.TriggerType);
            if isempty(trigger)
                trigger = 'Undeclared';
            end
            start = NaN; % JSON null for a non-timed trigger
            if strcmp(trigger, 'Timed')
                scheduled = f.StartTime;
                if isscalar(scheduled)
                    start = double(scheduled);
                end
            end
            domain = 'Undeclared';
            if isprop(f, 'Type')
                domain = char(f.Type);
            end
            rows{j} = struct('element', char(f.ModelElement), 'name', char(f.Name), ...
                'domain', domain, 'trigger', trigger, 'start_s', start, 'has_behavior', logical(f.HasBehavior));
        end
        entry.faults = rows;
        entry.status = 'READ';
    catch err
        entry.detail = err.message;
    end
    inventory.models{end+1} = entry;
end
twb.writeJson(outputFile, inventory);
end

function file = savedModel(model)
if ~bdIsLoaded(model)
    error('twb:inventory', 'Open the model in the company project before exporting.');
end
if strcmp(get_param(model, 'Dirty'), 'on')
    error('twb:inventory', 'The open model has unsaved edits. Export a controlled saved revision.');
end
file = get_param(model, 'FileName');
if isempty(file) || ~isfile(file)
    error('twb:inventory', 'The open model has no saved file.');
end
end
