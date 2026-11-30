function writeJson(path, s)
%WRITEJSON Write a complete UTF-8 document, preserving model names in every language.
bytes = unicode2native(jsonencode(s), 'UTF-8');
if isfolder(path)
    error('twb:io', 'expected a JSON file path: %s', path);
end
folder = fileparts(path);
if isempty(folder)
    folder = pwd;
end
temp = tempname(folder);
cleanup = onCleanup(@() discard(temp));
fid = fopen(temp, 'wb');
if fid < 0
    error('twb:io', 'cannot write %s', path);
end
n = fwrite(fid, bytes, 'uint8');
status = fclose(fid);
if n ~= numel(bytes) || status ~= 0
    error('twb:io', 'incomplete write to %s', path);
end
[ok, msg] = movefile(temp, path, 'f');
if ~ok
    error('twb:io', '%s: %s', path, msg);
end
end

function discard(path)
if exist(path, 'file') == 2
    delete(path);
end
end
