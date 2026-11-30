function s = readJson(path)
%READJSON  Decode one JSON file of the transfer package.
%   Workbench packages may contain escaped ASCII or UTF-8 company model names.
fid = fopen(path, 'rb');
if fid < 0
    error('twb:io', 'cannot open %s', path);
end
bytes = fread(fid, Inf, '*uint8')';
fclose(fid);
if numel(bytes) >= 3 && isequal(bytes(1:3), uint8([239 187 191]))
    bytes = bytes(4:end);
end
s = jsondecode(native2unicode(bytes, 'UTF-8'));
end
