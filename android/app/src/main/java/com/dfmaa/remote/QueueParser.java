package com.dfmaa.remote;

import org.json.JSONArray;

/** 解析与桌面端一致的“物品名称 | 数量”队列文本，并在本机先做完整校验。 */
final class QueueParser {

    private static final String[] SEPARATORS = {"|", "｜", "\t", ",", "，"};
    private static final int MAX_ITEMS = 200;
    private static final int MAX_NAME_LENGTH = 128;
    private static final int MAX_QUANTITY = 1_000_000;

    private QueueParser() {
    }

    static JSONArray parse(String text, String fieldLabel) {
        JSONArray result = new JSONArray();
        if (text == null) {
            return result;
        }
        String[] lines = text.split("\\r?\\n", -1);
        for (int i = 0; i < lines.length; i++) {
            int lineNo = i + 1;
            String line = lines[i].trim();
            if (line.isEmpty() || line.startsWith("#")) {
                continue;
            }
            String matchedSeparator = null;
            for (String separator : SEPARATORS) {
                if (line.contains(separator)) {
                    matchedSeparator = separator;
                    break;
                }
            }
            if (matchedSeparator == null) {
                throw new IllegalArgumentException(
                        fieldLabel + " 第 " + lineNo + " 行缺少分隔符，请使用“物品名称 | 数量”");
            }
            int split = line.lastIndexOf(matchedSeparator);
            String name = line.substring(0, split).trim();
            String quantityText = line.substring(split + matchedSeparator.length()).trim();
            if (name.isEmpty()) {
                throw new IllegalArgumentException(fieldLabel + " 第 " + lineNo + " 行缺少物品名称");
            }
            if (name.length() > MAX_NAME_LENGTH) {
                throw new IllegalArgumentException(
                        fieldLabel + " 第 " + lineNo + " 行物品名称超过 " + MAX_NAME_LENGTH + " 字");
            }
            int quantity;
            try {
                quantity = Integer.parseInt(quantityText);
            } catch (NumberFormatException e) {
                throw new IllegalArgumentException(
                        fieldLabel + " 第 " + lineNo + " 行数量必须是整数（-1 表示无限）");
            }
            if (quantity < -1 || quantity > MAX_QUANTITY) {
                throw new IllegalArgumentException(
                        fieldLabel + " 第 " + lineNo + " 行数量超出范围（-1 或 0~1000000）");
            }
            JSONArray entry = new JSONArray();
            entry.put(name);
            entry.put(quantity);
            result.put(entry);
            if (result.length() > MAX_ITEMS) {
                throw new IllegalArgumentException(fieldLabel + " 队列最多 " + MAX_ITEMS + " 项");
            }
        }
        return result;
    }
}
