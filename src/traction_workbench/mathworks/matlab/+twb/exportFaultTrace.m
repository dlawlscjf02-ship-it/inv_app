function trace = exportFaultTrace(bindingFile, runInfo, quantity, signalPath, signal, activityPath, activity, outputFile)
%EXPORTFAULTTRACE Export two explicitly identified, observed scalar timeseries from a completed run.
%   signal is DC-link truth voltage [V] or motor-shaft truth torque [N*m].
%   activity is the recorded Boolean injection status for this fault from SDI or the harness.
%   runInfo supplies the executed id, revision, fault (model/element/name) and conditions
%   (speed_rpm, torque_Nm) from the detailed run. The binding identifies its Python counterpart.
binding = twb.readJson(bindingFile);
if ~strcmp(binding.schema, 'twb-company-fault-binding/1')
    error('twb:trace', 'Choose a reviewed Workbench binding.');
end
for key = {'model', 'element', 'name'}
    if ~strcmp(runInfo.fault.(key{1}), binding.source.(key{1}))
        error('twb:trace', 'The logged fault differs from the selected binding.');
    end
end
if strcmp(quantity, 'dc_link_voltage')
    unit = 'V';
elseif strcmp(quantity, 'motor_shaft_torque')
    unit = 'N*m';
else
    error('twb:trace', 'Unsupported physical quantity.');
end
if ~isa(signal, 'timeseries') || ~isa(activity, 'timeseries') || ~strcmp(strtrim(char(string(signal.DataInfo.Units))), unit)
    error('twb:trace', 'Supply two timeseries and confirm the physical signal unit (%s).', unit);
end
[t, v] = scalarSeries(signal);
[at, active] = scalarSeries(activity);
if ~all(active == 0 | active == 1)
    error('twb:trace', 'The recorded fault status must be Boolean or 0/1.');
end
[~, ~, ext] = fileparts(outputFile);
if isfile(outputFile) || ~strcmpi(ext, '.json')
    error('twb:trace', 'Choose a new output JSON per run.');
end
trace = struct('schema', 'twb-company-fault-trace/1', 'origin', 'MATLAB_TIMESERIES', ...
    'run_id', char(runInfo.id), 'revision', char(runInfo.revision), 'release', version('-release'), ...
    'fault', runInfo.fault, 'conditions', runInfo.conditions, ...
    'binding_sha256', binding.binding_sha256, 'quantity', char(quantity), 'unit', unit, ...
    'signal_path', char(signalPath), 'activity_path', char(activityPath), ...
    'time_s', t, 'values', v, 'activity_time_s', at, 'fault_active', logical(active));
twb.writeJson(outputFile, trace);
end

function [t, v] = scalarSeries(series)
if ~any(strcmpi(series.TimeInfo.Units, {'seconds', 'second', 's'}))
    error('twb:trace', 'Both time bases must be in seconds with the reviewed common origin.');
end
t = double(series.Time(:));
data = series.Data;
if ~(isnumeric(data) || islogical(data)) || ~isreal(data) || ~isvector(data) || numel(data) ~= numel(t)
    error('twb:trace', 'Each trace must have one real scalar per timestamp.');
end
v = double(data(:));
if numel(t) < 2 || any(~isfinite(t)) || any(~isfinite(v)) || any(diff(t) < 0) || t(end) <= t(1)
    error('twb:trace', 'Invalid or incomplete timeseries.');
end
end
